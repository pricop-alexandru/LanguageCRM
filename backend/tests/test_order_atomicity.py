"""Order validation and atomic stock updates under failures and concurrency (US-12).

Concurrency tests use a real SQLite file: the shared in-memory test database has a
single connection, so it cannot exercise competing transactions.
"""

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
import threading
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app import order_service
from app.conversation import ConversationStore, get_conversation_store
from app.database import Base, Client, Order, Product
from app.main import app
from app.order_service import (
    InsufficientStockError,
    OrderProcessingError,
    place_order,
)


def make_engine(path: Path, busy_timeout: float = 5.0) -> Engine:
    return create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": busy_timeout},
    )


@pytest.fixture
def file_db(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(tmp_path / "orders.db")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False)
    engine.dispose()


def add_product(sessions: sessionmaker[Session], stock: int, price: float = 100.0) -> None:
    with sessions() as db:
        db.add(Product(name="Laptop Dell Latitude 5440", stock_quantity=stock, price=price))
        db.commit()


def snapshot(sessions: sessionmaker[Session]) -> tuple[int, int, int, int]:
    """Return (stock, orders, units ordered, clients)."""
    with sessions() as db:
        orders = db.query(Order).all()
        return (
            db.query(Product).one().stock_quantity,
            len(orders),
            sum(order.quantity for order in orders),
            db.query(Client).count(),
        )


def run_concurrently(
    sessions: sessionmaker[Session], quantities: list[int]
) -> tuple[Counter[str], list[int]]:
    """Start one order per quantity at the same moment, each on its own connection.

    Returns the outcome counts and the quantities of the refused orders.
    """
    barrier = threading.Barrier(len(quantities))
    outcomes: Counter[str] = Counter()
    refused: list[int] = []
    lock = threading.Lock()

    def worker(index: int, quantity: int) -> None:
        barrier.wait()
        with sessions() as db:
            try:
                place_order(
                    db,
                    product_name="Laptop Dell Latitude 5440",
                    quantity=quantity,
                    client_name=f"Client Concurent {index}",
                )
                outcome = "placed"
            except InsufficientStockError:
                outcome = "insufficient"
            except Exception as exc:  # pragma: no cover - reported by the assertion
                outcome = f"error: {exc!r}"
        with lock:
            outcomes[outcome] += 1
            if outcome == "insufficient":
                refused.append(quantity)

    threads = [
        threading.Thread(target=worker, args=(index, quantity))
        for index, quantity in enumerate(quantities)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcomes, refused


# --- Validation ---------------------------------------------------------------


def test_order_for_exactly_the_available_stock_is_valid(
    file_db: sessionmaker[Session],
) -> None:
    add_product(file_db, stock=3, price=5199.0)

    with file_db() as db:
        result = place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=3, client_name="Ion Popescu"
        )
        assert result.order.total_price == 15597.0

    assert snapshot(file_db) == (0, 1, 3, 1)


def test_order_above_available_stock_is_rejected_without_changes(
    file_db: sessionmaker[Session],
) -> None:
    add_product(file_db, stock=3)

    with file_db() as db, pytest.raises(InsufficientStockError) as excinfo:
        place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=4, client_name="Ion Popescu"
        )

    assert (excinfo.value.requested, excinfo.value.available) == (4, 3)
    assert snapshot(file_db) == (3, 0, 0, 0)


def test_stock_sold_after_the_check_is_detected_by_the_conditional_update(
    file_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another order commits between our stock check and our decrement."""
    add_product(file_db, stock=5)
    real_lookup = order_service.find_product_by_name

    def lookup_then_competing_sale(db: Session, name: str) -> Product | None:
        product = real_lookup(db, name)  # sees 5 in stock
        with file_db() as other:
            other.query(Product).update({Product.stock_quantity: 1})
            other.commit()
        return product

    monkeypatch.setattr(order_service, "find_product_by_name", lookup_then_competing_sale)

    with file_db() as db, pytest.raises(InsufficientStockError) as excinfo:
        place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=3, client_name="Ion Popescu"
        )

    assert excinfo.value.available == 1  # reports the fresh stock, not the stale 5
    assert snapshot(file_db) == (1, 0, 0, 0)


# --- Atomicity ----------------------------------------------------------------


def test_failure_at_commit_rolls_back_stock_and_new_client(
    file_db: sessionmaker[Session],
) -> None:
    add_product(file_db, stock=5)

    with file_db() as db:

        def failing_commit() -> None:
            raise RuntimeError("disk full")

        db.commit = failing_commit  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="disk full"):
            place_order(
                db,
                product_name="Laptop Dell Latitude 5440",
                quantity=2,
                client_name="Client Nou",
                phone="0722123456",
            )

    assert snapshot(file_db) == (5, 0, 0, 0)


def test_failure_while_saving_the_order_rolls_back_everything(
    file_db: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_product(file_db, stock=5)

    def broken_order(**_kwargs: Any) -> Order:
        raise RuntimeError("cannot build order")

    monkeypatch.setattr(order_service, "Order", broken_order)

    with file_db() as db, pytest.raises(RuntimeError):
        place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=2, client_name="Client Nou"
        )

    assert snapshot(file_db) == (5, 0, 0, 0)


# --- Concurrency --------------------------------------------------------------


def test_concurrent_orders_never_sell_the_same_stock(file_db: sessionmaker[Session]) -> None:
    add_product(file_db, stock=5)

    outcomes, _ = run_concurrently(file_db, [1] * 20)

    assert outcomes == Counter({"placed": 5, "insufficient": 15})
    assert snapshot(file_db) == (0, 5, 5, 5)


def test_concurrent_orders_with_different_quantities_conserve_stock(
    file_db: sessionmaker[Session],
) -> None:
    initial_stock = 10
    add_product(file_db, stock=initial_stock)

    outcomes, refused = run_concurrently(file_db, [3, 4, 2, 5, 1, 3, 4, 2, 5, 1, 3, 4])

    stock, orders, units_ordered, clients = snapshot(file_db)
    assert set(outcomes) <= {"placed", "insufficient"}, outcomes
    assert stock >= 0
    assert stock + units_ordered == initial_stock
    assert orders == clients == outcomes["placed"]
    # Stock only goes down, so a refused order must not fit even in what is left now.
    assert all(quantity > stock for quantity in refused), (refused, stock)


# --- Database locked (SQLite single writer) ------------------------------------


def hold_write_lock(engine: Engine, seconds: float) -> threading.Thread:
    """Keep an open write transaction for ``seconds`` on a separate connection."""
    started = threading.Event()

    def holder() -> None:
        connection = engine.raw_connection()
        try:
            connection.execute("BEGIN IMMEDIATE")
            started.set()
            threading.Event().wait(seconds)
            connection.rollback()
        finally:
            connection.close()

    thread = threading.Thread(target=holder)
    thread.start()
    started.wait(timeout=5)
    return thread


def test_order_is_retried_when_the_database_is_briefly_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine(tmp_path / "locked.db", busy_timeout=0.05)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    add_product(sessions, stock=5)
    monkeypatch.setattr(order_service, "LOCKED_RETRY_BACKOFF_SECONDS", 0.3)

    holder = hold_write_lock(engine, seconds=0.15)
    with sessions() as db:
        place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=2, client_name="Ion Popescu"
        )
    holder.join()

    assert snapshot(sessions) == (3, 1, 2, 1)
    engine.dispose()


def test_order_fails_cleanly_when_the_database_stays_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine(tmp_path / "locked.db", busy_timeout=0.02)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    add_product(sessions, stock=5)
    monkeypatch.setattr(order_service, "LOCKED_RETRY_BACKOFF_SECONDS", 0.01)

    holder = hold_write_lock(engine, seconds=1.0)
    with sessions() as db, pytest.raises(OrderProcessingError):
        place_order(
            db, product_name="Laptop Dell Latitude 5440", quantity=2, client_name="Client Nou"
        )
    holder.join()

    assert snapshot(sessions) == (5, 0, 0, 0)
    engine.dispose()


def test_other_database_errors_are_not_retried(
    test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def corrupt(*_args: Any, **_kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        raise OperationalError("UPDATE products", {}, Exception("disk I/O error"))

    monkeypatch.setattr(order_service, "_place_order_once", corrupt)

    with test_sessionmaker() as db, pytest.raises(OperationalError):
        place_order(db, product_name="Laptop", quantity=1, client_name="Ion Popescu")
    assert calls == 1


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("ro", "Nu s-a modificat nimic"), ("en", "Nothing was changed")],
)
def test_chat_reports_a_locked_database_instead_of_failing(
    locale: str,
    expected: str,
    test_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    store = ConversationStore(ttl_seconds=900)
    app.dependency_overrides[get_conversation_store] = lambda: store
    monkeypatch.setattr(order_service, "LOCKED_RETRY_BACKOFF_SECONDS", 0)

    def always_locked(*_args: Any, **_kwargs: Any) -> None:
        raise OperationalError("UPDATE products", {}, Exception("database is locked"))

    monkeypatch.setattr(order_service, "_place_order_once", always_locked)
    with test_sessionmaker() as db:
        db.add(Product(name="Laptopuri", stock_quantity=5, price=3000.0))
        db.commit()

    try:
        response = TestClient(app).post(
            "/api/command",
            json={"prompt": "Creează o comandă de 2 laptopuri pentru Ion Popescu", "locale": locale},
        )
    finally:
        app.dependency_overrides.pop(get_conversation_store, None)

    assert response.status_code == 200
    payload = response.json()
    assert expected in payload["reply"]
    assert payload["order_record"] is None
    with test_sessionmaker() as db:
        assert db.query(Product).one().stock_quantity == 5
        assert db.query(Order).count() == 0
        assert db.query(Client).count() == 0

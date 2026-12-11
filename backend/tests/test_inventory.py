from collections.abc import Iterator

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, Product, get_db
from app.main import app


@pytest.fixture
def database_session() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db() -> Iterator[Session]:
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield test_session
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


@pytest.fixture
def client(database_session: sessionmaker[Session]) -> Iterator[TestClient]:
    yield TestClient(app)


def test_stock_query_returns_current_quantity_without_changing_stock(
    client: TestClient, database_session: sessionmaker[Session]
) -> None:
    with database_session() as db:
        product = Product(name="Laptopuri", stock_quantity=7)
        db.add(product)
        db.commit()

    response = client.post(
        "/api/command", json={"prompt": "Câte laptopuri aveți?"}
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["intent"] == "stock_query"
    assert payload["reply"] == "Laptopuri: 7 bucăți disponibile în stoc."

    with database_session() as db:
        assert db.query(Product).one().stock_quantity == 7


def test_stock_query_reports_unknown_product(client: TestClient) -> None:
    response = client.post(
        "/api/command", json={"prompt": "Câte telefoane aveți?"}
    )

    assert response.status_code == 200
    assert response.json()["reply"] == 'Produsul "telefoane" nu există în catalog.'


def test_stock_query_uses_requested_locale(
    client: TestClient, database_session: sessionmaker[Session]
) -> None:
    with database_session() as db:
        db.add(Product(name="Wireless headphones", stock_quantity=3))
        db.commit()

    response = client.post(
        "/api/command",
        json={
            "prompt": "How many wireless headphones do you have in stock?",
            "locale": "en",
        },
    )

    assert response.status_code == 200
    assert response.json()["reply"] == (
        "Wireless headphones: 3 units available in stock."
    )


def test_stock_query_reports_zero_stock_as_unavailable(
    client: TestClient, database_session: sessionmaker[Session]
) -> None:
    with database_session() as db:
        db.add(Product(name="Monitoare", stock_quantity=0))
        db.commit()

    response = client.post(
        "/api/command", json={"prompt": "Câte monitoare aveți?"}
    )

    assert response.status_code == 200
    assert response.json()["reply"] == (
        "Monitoare: indisponibil momentan (0 bucăți în stoc)."
    )

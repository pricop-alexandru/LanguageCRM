"""Tests for adding products with initial stock and the demo catalog (US-08)."""

from collections.abc import Iterator
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app import database, main
from app.auth import get_current_role
from app.database import Product
from app.identity import normalize_name
from app.inventory_service import load_demo_products, seed_products
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def authorize_manager() -> Iterator[None]:
    """Run product domain tests under the manager role."""
    app.dependency_overrides[get_current_role] = lambda: "manager"
    yield
    app.dependency_overrides.pop(get_current_role, None)

HDMI = {"name": "Cablu HDMI 2m", "category": "Cabluri", "price": 39, "stock_quantity": 80}


def add(product: dict[str, Any]) -> Any:
    return client.post("/api/products", json=product)


def test_new_product_is_created_and_persisted(test_sessionmaker: sessionmaker[Session]) -> None:
    response = add(HDMI)

    assert response.status_code == 201
    assert response.json() == {
        "id": 1,
        "name": "Cablu HDMI 2m",
        "category": "Cabluri",
        "price": 39.0,
        "stock_quantity": 80,
        "critical_threshold": 5,
    }
    with test_sessionmaker() as db:
        stored = db.query(Product).one()
        assert (stored.name, stored.price, stored.stock_quantity) == ("Cablu HDMI 2m", 39.0, 80)


def test_new_product_appears_in_stock_list_immediately() -> None:
    add({"name": "Toner HP 59X negru", "price": 699, "stock_quantity": 4, "category": "Tonere"})
    add({"name": "Toner HP 59A negru", "price": 449.5, "stock_quantity": 10, "category": "Tonere"})

    response = client.get("/api/products")

    assert response.status_code == 200
    assert [(p["name"], p["price"], p["stock_quantity"]) for p in response.json()] == [
        ("Toner HP 59A negru", 449.5, 10),
        ("Toner HP 59X negru", 699.0, 4),
    ]


def test_zero_initial_stock_is_allowed() -> None:
    response = add({**HDMI, "stock_quantity": 0})
    assert response.status_code == 201
    assert response.json()["stock_quantity"] == 0


def test_price_is_rounded_and_name_whitespace_is_collapsed() -> None:
    response = add({"name": "  Cablu   HDMI 2m ", "price": 39.999, "stock_quantity": 1, "category": "Cabluri"})
    assert response.json()["name"] == "Cablu HDMI 2m"
    assert response.json()["price"] == 40.0


@pytest.mark.parametrize("name", ["Cablu HDMI 2m", "cablu hdmi 2M", "  CABLU  HDMI 2m"])
def test_product_name_is_unique(name: str, test_sessionmaker: sessionmaker[Session]) -> None:
    add(HDMI)
    response = add({**HDMI, "name": name})

    assert response.status_code == 409
    with test_sessionmaker() as db:
        assert db.query(Product).count() == 1


def test_uniqueness_ignores_diacritics() -> None:
    add({"name": "Hârtie copiator A4", "price": 29, "stock_quantity": 200, "category": "Hârtie"})
    assert add({"name": "Hartie copiator A4", "price": 29, "stock_quantity": 1, "category": "Hârtie"}).status_code == 409


@pytest.mark.parametrize(
    "invalid",
    [
        {**HDMI, "stock_quantity": -1},
        {**HDMI, "price": -0.01},
        {**HDMI, "name": "   "},
        {**HDMI, "name": ""},
        {**HDMI, "stock_quantity": 1.5},
        {"name": "Cablu HDMI 2m", "stock_quantity": 5},
        {"name": "Cablu HDMI 2m", "price": 39},
    ],
)
def test_invalid_products_are_rejected(
    invalid: dict[str, Any], test_sessionmaker: sessionmaker[Session]
) -> None:
    assert add(invalid).status_code == 422
    with test_sessionmaker() as db:
        assert db.query(Product).count() == 0


def test_demo_catalog_has_50_valid_products() -> None:
    catalog = load_demo_products()

    assert len(catalog) == 50
    assert len({normalize_name(p["name"]) for p in catalog}) == 50
    assert all(p["price"] >= 0 and p["stock_quantity"] >= 0 for p in catalog)
    assert any(p["stock_quantity"] == 0 for p in catalog)


@pytest.mark.parametrize(
    ("fragment", "expected_matches"),
    [
        ("thinkpad", 3),
        ("latitude", 2),
        ("m185", 2),
        ("evolve2 30", 2),
        ("cablu hdmi", 3),
        ("870 evo", 2),
        ("toner hp 59", 2),
        ("iphone 15", 3),
        ("hartie", 2),
    ],
)
def test_demo_catalog_has_similar_names_for_disambiguation(
    fragment: str, expected_matches: int
) -> None:
    names = [normalize_name(p["name"]) for p in load_demo_products()]
    assert sum(fragment in name for name in names) == expected_matches


def test_seeding_is_idempotent_and_keeps_existing_stock(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    add({"name": "Cablu HDMI 1m", "price": 25, "stock_quantity": 3, "category": "Cabluri"})

    with test_sessionmaker() as db:
        assert seed_products(db) == 49
        assert seed_products(db) == 0
        assert db.query(Product).count() == 50
        hdmi = db.query(Product).filter(Product.normalized_name == "cablu hdmi 1m").one()
        assert (hdmi.price, hdmi.stock_quantity) == (25.0, 3)


def test_seeded_products_are_listed(test_sessionmaker: sessionmaker[Session]) -> None:
    with test_sessionmaker() as db:
        seed_products(db)

    products = client.get("/api/products").json()
    assert len(products) == 50
    assert {"name": "Cablu HDMI 2m", "price": 39.0, "stock_quantity": 80} in [
        {k: p[k] for k in ("name", "price", "stock_quantity")} for p in products
    ]
    assert all(p["critical_threshold"] == 5 for p in products)


def test_stock_list_reflects_current_database_state() -> None:
    """US-10: the dashboard feed mirrors live DB stock, including zero stock."""
    add({**HDMI, "stock_quantity": 0})
    add({"name": "Toner HP 59A negru", "price": 449.5, "stock_quantity": 3, "category": "Tonere"})

    products = {p["name"]: p for p in client.get("/api/products").json()}

    assert products["Cablu HDMI 2m"]["stock_quantity"] == 0
    assert products["Toner HP 59A negru"]["stock_quantity"] == 3


def test_startup_seeds_an_empty_database_only(
    test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main, "SessionLocal", test_sessionmaker)

    with TestClient(app):
        pass
    with test_sessionmaker() as db:
        assert db.query(Product).count() == 50
        db.query(Product).filter(Product.normalized_name == "cablu hdmi 5m").delete()
        db.commit()

    with TestClient(app):
        pass
    with test_sessionmaker() as db:
        assert db.query(Product).count() == 49


def test_init_db_adds_price_to_existing_products_table(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE products (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
                "normalized_name VARCHAR NOT NULL, stock_quantity INTEGER NOT NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO products (id, name, normalized_name, stock_quantity) "
                "VALUES (1, 'Laptop', 'laptop', 7)"
            )
        )
    monkeypatch.setattr(database, "engine", engine)

    database.init_db()

    with engine.connect() as connection:
        row = connection.execute(text("SELECT price, stock_quantity FROM products")).one()
    assert row == (0, 7)
    engine.dispose()

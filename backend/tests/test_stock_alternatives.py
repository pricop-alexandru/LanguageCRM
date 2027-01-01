"""Alternatives offered when an order asks for more than is in stock (US-13)."""

from collections.abc import Iterator
import copy
import json
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app import database
from app.auth import get_current_role
from app.conversation import ConversationStore, get_conversation_store
from app.database import DEFAULT_PRODUCT_CATEGORY, Order as DBOrder, Product as DBProduct
from app.inventory_service import find_similar_products, load_demo_products, seed_products
from app.main import app
from app.stock_offer import OfferChoice, StockOffer, choose_from_offer

client = TestClient(app)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def deterministic_chat(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Iterator[None]:
    """Use the deterministic engine and a fresh conversation store with a fake clock."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    store = ConversationStore(ttl_seconds=900, clock=clock)
    app.dependency_overrides[get_conversation_store] = lambda: store
    yield
    app.dependency_overrides.pop(get_conversation_store, None)
    app.dependency_overrides.pop(get_current_role, None)


@pytest.fixture
def catalog(test_sessionmaker: sessionmaker[Session]) -> None:
    with test_sessionmaker() as db:
        seed_products(db)


def send(prompt: str, conversation_id: str | None = None, locale: str = "ro") -> dict[str, Any]:
    body: dict[str, Any] = {"prompt": prompt, "locale": locale}
    if conversation_id is not None:
        body["conversation_id"] = conversation_id
    response = client.post("/api/command", json=body)
    assert response.status_code == 200
    return response.json()


def stock(sessions: sessionmaker[Session], name: str) -> int:
    with sessions() as db:
        return db.query(DBProduct).filter(DBProduct.name == name).one().stock_quantity


def order_count(sessions: sessionmaker[Session]) -> int:
    with sessions() as db:
        return db.query(DBOrder).count()


MX_ANYWHERE = "Mouse Logitech MX Anywhere 3S"  # 2 in stock, 399 RON
MX_MASTER = "Mouse Logitech MX Master 3S"  # 9 in stock, 499 RON
ORDER_MX_ANYWHERE = f"Vreau să comand 5 {MX_ANYWHERE} pentru Ion Popescu"


# --- Categories -----------------------------------------------------------------


def test_every_demo_product_has_a_category() -> None:
    catalog_items = load_demo_products()
    assert all(item["category"].strip() for item in catalog_items)
    assert {"Laptopuri", "Monitoare", "Mouse-uri", "Cabluri"} <= {
        item["category"] for item in catalog_items
    }


def test_seeded_products_keep_their_category(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    products = {p["name"]: p for p in client.get("/api/products").json()}
    assert products["Laptop Dell Latitude 5440"]["category"] == "Laptopuri"
    assert products["Cablu HDMI 2m"]["category"] == "Cabluri"


def test_new_product_requires_a_category() -> None:
    app.dependency_overrides[get_current_role] = lambda: "manager"
    product = {"name": "Router TP-Link", "price": 199, "stock_quantity": 4}

    assert client.post("/api/products", json=product).status_code == 422
    assert client.post("/api/products", json={**product, "category": "  "}).status_code == 422

    created = client.post("/api/products", json={**product, "category": " Rețelistică "})
    assert created.status_code == 201
    assert created.json()["category"] == "Rețelistică"


def test_new_product_reuses_the_spelling_of_an_existing_category(catalog: None) -> None:
    app.dependency_overrides[get_current_role] = lambda: "manager"
    response = client.post(
        "/api/products",
        json={"name": "Casti Jabra Evolve2 40", "price": 499, "stock_quantity": 3, "category": "casti"},
    )
    assert response.json()["category"] == "Căști"


def test_init_db_adds_categories_to_existing_products(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE products (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
                "normalized_name VARCHAR NOT NULL, stock_quantity INTEGER NOT NULL, "
                "price FLOAT NOT NULL DEFAULT 0)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO products (id, name, normalized_name, stock_quantity) VALUES "
                "(1, 'Cablu HDMI 2m', 'cablu hdmi 2m', 80), (2, 'Imprimanta', 'imprimanta', 2)"
            )
        )
    monkeypatch.setattr(database, "engine", engine)

    database.init_db()

    with engine.connect() as connection:
        rows = connection.execute(text("SELECT name, category FROM products ORDER BY id")).all()
    assert rows == [("Cablu HDMI 2m", "Cabluri"), ("Imprimanta", DEFAULT_PRODUCT_CATEGORY)]
    engine.dispose()


# --- Similar products -----------------------------------------------------------


def test_similar_products_are_in_stock_same_category_and_closest_in_price(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        monitor = db.query(DBProduct).filter(DBProduct.name == 'Monitor Dell U2723QE 27" 4K').one()
        similar = [p.name for p in find_similar_products(db, monitor)]
    assert similar == ['Monitor Dell P2723 27"', 'Monitor LG 27UL500 27" 4K', 'Monitor Dell P2423 24"']


def test_out_of_stock_products_are_never_suggested(test_sessionmaker: sessionmaker[Session]) -> None:
    with test_sessionmaker() as db:
        db.add_all(
            [
                DBProduct(name="SSD A", category="Stocare", price=300, stock_quantity=1),
                DBProduct(name="SSD B", category="Stocare", price=301, stock_quantity=0),
                DBProduct(name="SSD C", category="Stocare", price=900, stock_quantity=4),
                DBProduct(name="Cablu", category="Cabluri", price=300, stock_quantity=9),
            ]
        )
        db.commit()
        ssd_a = db.query(DBProduct).filter(DBProduct.name == "SSD A").one()
        assert [p.name for p in find_similar_products(db, ssd_a)] == ["SSD C"]


def test_uncategorized_products_have_no_alternatives(test_sessionmaker: sessionmaker[Session]) -> None:
    with test_sessionmaker() as db:
        db.add_all(
            [
                DBProduct(name="Produs A", price=10, stock_quantity=1),
                DBProduct(name="Produs B", price=10, stock_quantity=5),
            ]
        )
        db.commit()
        product = db.query(DBProduct).filter(DBProduct.name == "Produs A").one()
        assert find_similar_products(db, product) == []


# --- Reading the answer to an offer ---------------------------------------------

OFFER = StockOffer(
    product=MX_ANYWHERE,
    requested=5,
    available=2,
    client="Ion Popescu",
    alternatives=(MX_MASTER, "Mouse wireless Logitech M190", "Mouse wireless Logitech M185 albastru"),
)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("da", OfferChoice(MX_ANYWHERE, 2)),
        ("DA!", OfferChoice(MX_ANYWHERE, 2)),
        ("Da, te rog", OfferChoice(MX_ANYWHERE, 2)),
        ("ok, 1", OfferChoice(MX_ANYWHERE, 1)),
        ("ok 1 bucată", OfferChoice(MX_ANYWHERE, 1)),
        ("de acord, comandă cele disponibile", OfferChoice(MX_ANYWHERE, 2)),
        ("yes please", OfferChoice(MX_ANYWHERE, 2)),
        ("ok, one", OfferChoice(MX_ANYWHERE, 1)),
        ("MX Master", OfferChoice(MX_MASTER, 5)),
        ("vreau 3 de la M190", OfferChoice("Mouse wireless Logitech M190", 3)),
        ("albastru", OfferChoice("Mouse wireless Logitech M185 albastru", 5)),
    ],
)
def test_answers_that_accept_the_offer(answer: str, expected: OfferChoice) -> None:
    assert choose_from_offer(answer, OFFER) == expected


@pytest.mark.parametrize(
    "answer",
    ["nu", "nu, mulțumesc", "anulează", "da, dar vreau altceva", "Câte laptopuri aveți?", "Logitech", ""],
)
def test_answers_that_do_not_accept_the_offer(answer: str) -> None:
    assert choose_from_offer(answer, OFFER) is None


def test_words_of_the_product_name_are_not_read_as_a_quantity() -> None:
    offer = StockOffer(
        product='Monitor Dell U2723QE 27" 4K',
        requested=4,
        available=3,
        client="Ion Popescu",
        alternatives=('Monitor Dell P2723 27"', 'Monitor LG 27UL500 27" 4K'),
    )
    assert choose_from_offer('Monitor Dell P2723 27"', offer) == OfferChoice('Monitor Dell P2723 27"', 4)


def test_yes_is_not_an_acceptance_when_nothing_is_available() -> None:
    offer = StockOffer(product="X", requested=2, available=0, client="Ion", alternatives=("Y",))
    assert choose_from_offer("da", offer) is None


# --- Chat flow -----------------------------------------------------------------


def test_insufficient_stock_offers_available_quantity_and_alternatives(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    payload = send(ORDER_MX_ANYWHERE)

    assert payload["order_record"] is None
    reply = payload["reply"]
    assert "Stoc insuficient" in reply
    assert "cele 2 bucăți disponibile" in reply
    assert f"{MX_MASTER} (9 buc., 499.00 RON)" in reply
    assert "Mouse wireless Logitech M190" in reply
    assert "Orice alt răspuns anulează oferta" in reply
    assert stock(test_sessionmaker, MX_ANYWHERE) == 2
    assert order_count(test_sessionmaker) == 0


def test_yes_orders_the_available_quantity(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    payload = send("da", cid)

    assert payload["intent"] == "order"
    assert payload["order_record"]["quantity"] == 2
    assert payload["order_record"]["product_name"] == MX_ANYWHERE
    assert payload["order_record"]["client_name"] == "Ion Popescu"
    assert stock(test_sessionmaker, MX_ANYWHERE) == 0
    # The offer was used up: a second "da" does not order anything.
    send("da", cid)
    assert order_count(test_sessionmaker) == 1


def test_ok_with_a_quantity_orders_that_quantity(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    payload = send("ok, 1", cid)

    assert payload["order_record"]["quantity"] == 1
    assert stock(test_sessionmaker, MX_ANYWHERE) == 1


def test_naming_a_suggested_product_orders_it(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    payload = send("MX Master", cid)

    assert payload["order_record"]["product_name"] == MX_MASTER
    assert payload["order_record"]["quantity"] == 5
    assert stock(test_sessionmaker, MX_MASTER) == 4
    assert stock(test_sessionmaker, MX_ANYWHERE) == 2


def test_asking_for_more_than_available_gets_a_new_offer(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    refused = send("ok, 4", cid)
    assert refused["order_record"] is None
    assert "cele 2 bucăți disponibile" in refused["reply"]

    assert send("da", cid)["order_record"]["quantity"] == 2


def test_any_other_answer_cancels_the_offer_and_is_handled_normally(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    payload = send("Câte Cablu HDMI 2m aveți?", cid)
    assert payload["intent"] == "stock_query"
    assert "80" in payload["reply"]

    send("da", cid)
    assert order_count(test_sessionmaker) == 0


def test_offer_expires_with_the_conversation(
    catalog: None, test_sessionmaker: sessionmaker[Session], clock: Clock
) -> None:
    cid = send(ORDER_MX_ANYWHERE)["conversation_id"]

    clock.now += 901
    send("da", cid)

    assert order_count(test_sessionmaker) == 0


def test_no_offer_when_nothing_is_available_and_there_are_no_alternatives(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Imprimanta", price=900, stock_quantity=0))
        db.commit()

    payload = send("Vreau să comand 2 Imprimanta pentru Ion Popescu")

    assert "Stoc insuficient" in payload["reply"]
    assert "anulează oferta" not in payload["reply"]


def test_offer_in_english(catalog: None, test_sessionmaker: sessionmaker[Session]) -> None:
    payload = send(f"I want to order 5 {MX_ANYWHERE} for Ion Popescu", locale="en")
    assert 'reply "yes"' in payload["reply"]
    assert "Similar products in stock" in payload["reply"]

    confirmed = send("yes", payload["conversation_id"], locale="en")

    assert confirmed["order_record"]["quantity"] == 2


# --- Agent flow -----------------------------------------------------------------


class FakeAgent:
    """Answers each agent request with the next scripted message and records payloads."""

    def __init__(self, *messages: dict[str, Any]) -> None:
        self.messages = list(messages)
        self.payloads: list[dict[str, Any]] = []

    def post(self, _url: str, json: dict[str, Any], headers: dict[str, str]) -> MagicMock:
        if "tools" not in json:
            raise RuntimeError("offline")  # keep the parser's LLM calls offline
        self.payloads.append(copy.deepcopy(json))
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": self.messages.pop(0)}]}
        return response


def agent_send(fake: FakeAgent, prompt: str, conversation_id: str | None = None) -> dict[str, Any]:
    with patch("httpx.Client") as http:
        http.return_value.__enter__.return_value.post.side_effect = fake.post
        return send(prompt, conversation_id)


def test_agent_order_with_insufficient_stock_gets_the_same_offer(
    catalog: None, test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    order = {"product_name": MX_ANYWHERE, "quantity": 5, "client_name": "Ion Popescu"}
    fake = FakeAgent(
        {
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "place_order", "arguments": json.dumps(order)},
                }
            ]
        },
        # The model's own wording is replaced by the offer the server will accept.
        {"content": "Nu avem stoc suficient, îmi pare rău."},
    )

    payload = agent_send(fake, ORDER_MX_ANYWHERE)

    assert "cele 2 bucăți disponibile" in payload["reply"]
    assert MX_MASTER in payload["reply"]
    tool_output = json.loads(fake.payloads[1]["messages"][-1]["content"])["untrusted_data"]
    assert tool_output["error"] == "insufficient_stock"
    assert tool_output["alternatives"][0] == MX_MASTER

    # The answer to the offer is handled on the server without calling OpenRouter.
    confirmed = agent_send(fake, "da", payload["conversation_id"])

    assert len(fake.payloads) == 2
    assert confirmed["order_record"]["quantity"] == 2
    assert stock(test_sessionmaker, MX_ANYWHERE) == 0

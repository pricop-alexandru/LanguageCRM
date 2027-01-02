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

from app import database, dialogue
from app.auth import get_current_role
from app.agent import _execute_tool
from app.conversation import ConversationState, ConversationStore, get_conversation_store
from app.database import DEFAULT_PRODUCT_CATEGORY, Order as DBOrder, Product as DBProduct
from app.inventory_service import (
    find_matching_products,
    find_product_by_name,
    match_choice,
    find_similar_products,
    load_demo_products,
    seed_products,
)
from app.main import app
from app.schemas import ExtractedEntities, ParsedMessage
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


# --- Alternatives need enough stock -------------------------------------------------


def test_alternatives_have_at_least_the_requested_quantity(catalog: None) -> None:
    # Monitor Dell U2723QE has 3 in stock. LG 27UL500 is close in price but has only 7.
    payload = send('Vreau să comand 10 Monitor Dell U2723QE 27" 4K pentru Ion Popescu')

    assert "Monitor LG 27UL500" not in payload["reply"]
    for name in ('Monitor Dell P2723 27"', 'Monitor Dell P2423 24"', 'Monitor LG 24MK430H 24"'):
        assert name in payload["reply"]


def test_no_alternative_with_enough_stock_offers_only_the_available_quantity(catalog: None) -> None:
    payload = send(f"Vreau să comand 100 {MX_ANYWHERE} pentru Ion Popescu")

    assert "cele 2 bucăți disponibile" in payload["reply"]
    assert MX_MASTER not in payload["reply"]
    assert "Logitech M185" not in payload["reply"]


def test_find_similar_products_filters_by_minimum_quantity(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        product = db.query(DBProduct).filter(DBProduct.name == MX_ANYWHERE).one()
        names = [p.name for p in find_similar_products(db, product, min_quantity=40)]

    # M185 albastru (35 in stock) is left out; the rest are closest in price first.
    assert names == ["Mouse wireless Logitech M190", "Mouse wireless Logitech M185 gri"]


# --- Product lookup by partial name -------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Laptop Dell Latitude 5540", "Laptop Dell Latitude 5540"),
        ("Dell Latitude 5540", "Laptop Dell Latitude 5540"),
        ("latitude 5540", "Laptop Dell Latitude 5540"),
        ("ThinkPad E14", "Laptop Lenovo ThinkPad E14 Gen 5"),
        ("laptopuri E14", "Laptop Lenovo ThinkPad E14 Gen 5"),
        ("Monitor Dell P2423", 'Monitor Dell P2423 24"'),
        ("MX Master", MX_MASTER),
    ],
)
def test_partial_product_name_finds_the_only_match(
    catalog: None, test_sessionmaker: sessionmaker[Session], query: str, expected: str
) -> None:
    with test_sessionmaker() as db:
        product = find_product_by_name(db, query)
        assert product is not None and product.name == expected


@pytest.mark.parametrize("query", ["Dell Latitude", "Laptop", "Monitor Dell", "Logitech M185", "Dell XPS 13"])
def test_ambiguous_or_unknown_partial_name_finds_nothing(
    catalog: None, test_sessionmaker: sessionmaker[Session], query: str
) -> None:
    with test_sessionmaker() as db:
        assert find_product_by_name(db, query) is None


def test_order_with_a_short_product_name_orders_that_product(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    payload = send("Comandă 2 Dell Latitude 5540 pentru Ion Popescu")

    assert payload["order_record"]["product_name"] == "Laptop Dell Latitude 5540"
    assert stock(test_sessionmaker, "Laptop Dell Latitude 5540") == 2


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

    # A message the local parser cannot read as an order still reaches the agent.
    payload = agent_send(fake, f"Pune-mi și mie {MX_ANYWHERE}, cinci bucăți, pe Ion Popescu")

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


def test_complete_order_above_stock_is_answered_before_the_agent(
    catalog: None, test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent used to check the stock and answer by itself, with no alternatives."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    check = {"product_name": MX_ANYWHERE}
    fake = FakeAgent(
        {
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "check_stock", "arguments": json.dumps(check)},
                }
            ]
        },
        {"content": "Avem doar 2 bucăți. Le doriți?"},
    )

    payload = agent_send(fake, ORDER_MX_ANYWHERE)

    assert fake.payloads == []
    assert payload["intent"] == "order"
    assert "cele 2 bucăți disponibile" in payload["reply"]
    assert MX_MASTER in payload["reply"]
    assert stock(test_sessionmaker, MX_ANYWHERE) == 2

    confirmed = agent_send(fake, MX_MASTER.split()[-2] + " 3S", payload["conversation_id"])

    assert fake.payloads == []
    assert confirmed["order_record"]["product_name"] == MX_MASTER
    assert confirmed["order_record"]["quantity"] == 5


def test_short_product_name_above_stock_gets_the_offer(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()

    payload = agent_send(fake, "Comandă 10 Dell Latitude 5540 pentru Ion Popescu")

    assert fake.payloads == []
    assert "Laptop Dell Latitude 5540" in payload["reply"]
    assert "cele 4 bucăți disponibile" in payload["reply"]


@pytest.mark.parametrize("client_answer", ["Maria Ionescu", "pentru Maria Ionescu"])
def test_order_without_a_client_asks_for_it_after_the_offer_is_accepted(
    catalog: None,
    test_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    client_answer: str,
) -> None:
    """The agent used to answer by itself or invent a client such as "Anonim"."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()

    offered = agent_send(fake, f"Vreau 5 {MX_ANYWHERE}")
    asked = agent_send(fake, "ok, 2", offered["conversation_id"])
    placed = agent_send(fake, client_answer, offered["conversation_id"])

    assert fake.payloads == []
    assert "cele 2 bucăți disponibile" in offered["reply"]
    assert asked["needs_clarification"] is True
    assert asked["missing_fields"] == ["client"]
    assert placed["order_record"]["client_name"] == "Maria Ionescu"
    assert placed["order_record"]["quantity"] == 2
    assert stock(test_sessionmaker, MX_ANYWHERE) == 0


def test_client_answer_after_an_offer_ignores_the_llm_parser(
    catalog: None,
    test_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LLM parser once read "pentru Ion Popescu" as a request to add a client."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()
    monkeypatch.setattr(
        dialogue,
        "_parse",
        lambda prompt, catalog: ParsedMessage(
            intent="add_client", entities=ExtractedEntities(client="Ion Popescu")
        ),
    )

    offered = agent_send(fake, f"Vreau 5 {MX_ANYWHERE}")
    agent_send(fake, "da", offered["conversation_id"])
    placed = agent_send(fake, "pentru Ion Popescu", offered["conversation_id"])

    assert placed["order_record"]["client_name"] == "Ion Popescu"
    assert placed["order_record"]["quantity"] == 2


def test_order_within_stock_still_goes_to_the_agent(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent({"content": "Pentru ce client este comanda?"})

    agent_send(fake, f"Vreau să comand 1 {MX_ANYWHERE} pentru Ion Popescu")

    assert len(fake.payloads) == 1


# --- Generic orders ("I want 5 laptops") -----------------------------------------

LAPTOPS_WITH_5 = [
    "Laptop Lenovo ThinkPad E14 Gen 5",  # 12
    "Laptop Lenovo ThinkPad E16 Gen 1",  # 8
    "Laptop Lenovo ThinkPad T14 Gen 4",  # 5
    "Laptop Dell Latitude 5440",  # 10
]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("laptops", 6),
        ("laptopuri", 6),
        ("mouse-uri", 5),
        ("monitors", 6),
        ("imprimante", 0),
    ],
)
def test_find_matching_products_by_name_or_category(
    catalog: None, test_sessionmaker: sessionmaker[Session], query: str, expected: int
) -> None:
    with test_sessionmaker() as db:
        assert len(find_matching_products(db, query)) == expected


def test_generic_order_suggests_only_products_with_enough_stock(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()

    payload = agent_send(fake, "Vreau 5 laptopuri")

    assert fake.payloads == []
    assert payload["missing_fields"] == ["product", "client"]
    for name in LAPTOPS_WITH_5:
        assert name in payload["reply"]
    assert "Dell Latitude 5540" not in payload["reply"]  # 4 in stock
    assert "HP ProBook" not in payload["reply"]  # out of stock


def test_asking_what_is_available_repeats_the_filtered_choices(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()

    first = agent_send(fake, "Vreau 5 laptopuri")
    listed = agent_send(fake, "ce laptopuri aveți?", first["conversation_id"])

    assert fake.payloads == []
    assert listed["reply"] == first["reply"]
    assert "Dell Latitude 5540" not in listed["reply"]


def test_generic_order_then_product_then_client_places_the_order(
    catalog: None, test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent()

    first = send("I want 5 laptops", locale="en")
    asked = send("ThinkPad E14", first["conversation_id"], locale="en")
    with patch("httpx.Client") as http:
        http.return_value.__enter__.return_value.post.side_effect = fake.post
        placed = send("John Smith", first["conversation_id"], locale="en")

    assert "Laptop Lenovo ThinkPad E14 Gen 5" in asked["reply"]  # the catalog name
    assert asked["missing_fields"] == ["client"]
    assert placed["order_record"]["client_name"] == "John Smith"
    assert placed["order_record"]["product_name"] == "Laptop Lenovo ThinkPad E14 Gen 5"
    assert placed["order_record"]["quantity"] == 5
    assert stock(test_sessionmaker, "Laptop Lenovo ThinkPad E14 Gen 5") == 7


def test_client_named_with_a_generic_order_is_not_asked_again(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    first = send("Vreau 5 laptopuri pentru Ion Popescu")
    placed = send("Dell Latitude 5440", first["conversation_id"])

    assert first["missing_fields"] == ["product"]
    assert placed["order_record"]["client_name"] == "Ion Popescu"
    assert placed["order_record"]["product_name"] == "Laptop Dell Latitude 5440"
    assert stock(test_sessionmaker, "Laptop Dell Latitude 5440") == 5


def test_generic_order_above_every_stock_lists_what_is_in_stock(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    first = send("Vreau 15 laptopuri")
    chosen = send("ThinkPad E14", first["conversation_id"])
    accepted = send("da", first["conversation_id"])
    placed = send("Ion Popescu", first["conversation_id"])

    assert "nu are 15 bucăți" in first["reply"]
    assert "Dell Latitude 5540" in first["reply"]
    assert "HP ProBook" not in first["reply"]
    # The chosen product cannot fill the order: the stock offer comes before the client.
    assert "disponibile doar 12 bucăți" in chosen["reply"]
    assert accepted["missing_fields"] == ["client"]
    assert placed["order_record"]["quantity"] == 12
    assert stock(test_sessionmaker, "Laptop Lenovo ThinkPad E14 Gen 5") == 0


def test_generic_order_with_nothing_in_stock_keeps_no_pending_order(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        for product in db.query(DBProduct).filter(DBProduct.category == "Laptopuri"):
            product.stock_quantity = 0
        db.commit()

    payload = send("Vreau 5 laptopuri")

    assert payload["reply"] == "Momentan niciun produs „laptopuri” nu este în stoc."
    assert payload["missing_fields"] == []


def test_agent_list_products_can_filter_by_minimum_quantity(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        result = _execute_tool("list_products", {"min_quantity": 40}, db, ConversationState())

    products = result.output["products"]
    assert products
    assert all(p["stock_quantity"] >= 40 for p in products)
    assert result.reply is not None and "Laptop" not in result.reply


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("I want the e16 gen 1", "Laptop Lenovo ThinkPad E16 Gen 1"),
        ("vreau pe cel E16", "Laptop Lenovo ThinkPad E16 Gen 1"),
        ("ok T14 please", "Laptop Lenovo ThinkPad T14 Gen 4"),
        ("Dell", "Laptop Dell Latitude 5440"),
        ("e14 gen 5 for John Smith", "Laptop Lenovo ThinkPad E14 Gen 5"),
        ("the ThinkPad", None),
        ("Lenovo", None),
        ("the cheapest one", None),
    ],
)
def test_match_choice_ignores_filler_words(answer: str, expected: str | None) -> None:
    assert match_choice(answer, tuple(LAPTOPS_WITH_5)) == expected


def test_choice_with_filler_words_places_the_chosen_product(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    """ "I want the e16 gen 1" used to be looked up as the product "the e16 gen 1"."""
    first = send("I want 5 laptops", locale="en")
    asked = send("I want the e16 gen 1", first["conversation_id"], locale="en")
    placed = send("Ion Popescu", first["conversation_id"], locale="en")

    assert "Laptop Lenovo ThinkPad E16 Gen 1" in asked["reply"]
    assert placed["order_record"]["product_name"] == "Laptop Lenovo ThinkPad E16 Gen 1"
    assert placed["order_record"]["quantity"] == 5
    assert stock(test_sessionmaker, "Laptop Lenovo ThinkPad E16 Gen 1") == 3


def test_product_and_client_in_one_answer(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    first = send("Vreau 5 laptopuri")
    placed = send("E16 pentru Ion Popescu", first["conversation_id"])

    assert placed["order_record"]["client_name"] == "Ion Popescu"
    assert placed["order_record"]["product_name"] == "Laptop Lenovo ThinkPad E16 Gen 1"


def test_unclear_choice_lists_the_suggestions_again(catalog: None) -> None:
    first = send("I want 5 laptops", locale="en")
    again = send("the ThinkPad", first["conversation_id"], locale="en")

    assert again["reply"] == first["reply"]
    assert again["missing_fields"] == ["product", "client"]
    assert again["order_record"] is None


def test_short_answer_picks_among_the_listed_products_only(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    """Dell Latitude 5540 (4 in stock) is not listed for 5 laptops, so "Dell" is not ambiguous."""
    first = send("Vreau 5 laptopuri")
    placed = send("vreau pe cel Dell pentru Ion Popescu", first["conversation_id"])

    assert placed["order_record"]["product_name"] == "Laptop Dell Latitude 5440"

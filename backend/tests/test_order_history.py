"""Tests for client order history and product recommendations (US-15)."""

from collections.abc import Iterator
import copy
import json
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.auth import get_current_role
from app.conversation import ConversationStore, get_conversation_store
from app.database import Client as DBClient, Product as DBProduct
from app.history_service import recommend_products
from app.inventory_service import seed_products
from app.main import app
from app.nlp.fallback import extract_order_history_client
from app.order_service import place_order

client = TestClient(app)

M190 = "Mouse wireless Logitech M190"  # 79 RON
M185_BLUE = "Mouse wireless Logitech M185 albastru"  # 69 RON
M185_GREY = "Mouse wireless Logitech M185 gri"  # 69 RON
MX_ANYWHERE = "Mouse Logitech MX Anywhere 3S"  # 399 RON
K120 = "Tastatură Logitech K120 USB"  # 59 RON
K270 = "Tastatură wireless Logitech K270"  # 129 RON
MX_KEYS_MINI = "Tastatură Logitech MX Keys Mini"  # 449 RON
KEYCHRON = "Tastatură mecanică Keychron K2"  # out of stock
PAPER_A4 = "Hârtie copiator A4 80g/mp, 500 coli"  # 29 RON
PAPER_A3 = "Hârtie copiator A3 80g/mp, 500 coli"  # 59 RON


@pytest.fixture(autouse=True)
def deterministic_chat(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    store = ConversationStore()
    app.dependency_overrides[get_conversation_store] = lambda: store
    yield
    app.dependency_overrides.pop(get_conversation_store, None)
    app.dependency_overrides.pop(get_current_role, None)


@pytest.fixture
def catalog(test_sessionmaker: sessionmaker[Session]) -> None:
    with test_sessionmaker() as db:
        seed_products(db)


def as_role(role: str) -> None:
    app.dependency_overrides[get_current_role] = lambda: role


def order(sessions: sessionmaker[Session], product: str, quantity: int = 1, name: str = "Ion Popescu") -> int:
    with sessions() as db:
        return place_order(db, product_name=product, quantity=quantity, client_name=name).client.id


def product_id(db: Session, name: str) -> int:
    return db.query(DBProduct).filter(DBProduct.name == name).one().id


def send(prompt: str, locale: str = "ro") -> dict[str, Any]:
    response = client.post("/api/command", json={"prompt": prompt, "locale": locale})
    assert response.status_code == 200
    return response.json()


# --- Question detection ---------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "name"),
    [
        ("Ce a comandat Ion Popescu?", "Ion Popescu"),
        ("ce a mai comandat clientul Maria Ionescu până acum?", "Maria Ionescu"),
        ("CE A CUMPARAT ION POPESCU", "ION POPESCU"),
        ("Istoricul comenzilor pentru Ion Popescu", "Ion Popescu"),
        ("Arată-mi comenzile lui Ștefan Bălan", "Ștefan Bălan"),
        ("What did John Smith order?", "John Smith"),
        ("order history for customer Jane Doe", "Jane Doe"),
        ("Show me the orders placed by Jane Doe", "Jane Doe"),
    ],
)
def test_history_questions_are_recognized(prompt: str, name: str) -> None:
    assert extract_order_history_client(prompt) == name


@pytest.mark.parametrize(
    "prompt",
    [
        "Vreau să comand 3 laptopuri pentru Ion Popescu",
        "Câte monitoare aveți?",
        "Ce produse aveți?",
        "I want to order 2 mice for John Smith",
        "How many keyboards do you have?",
    ],
)
def test_other_messages_are_not_history_questions(prompt: str) -> None:
    assert extract_order_history_client(prompt) is None


# --- Recommendations ------------------------------------------------------------


def test_recommendations_prefer_the_current_category_and_unbought_products(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    client_id = order(test_sessionmaker, K120)
    order(test_sessionmaker, M190)
    with test_sessionmaker() as db:
        names = [p.name for p in recommend_products(db, client_id, product_id(db, M190))]

    # Same category first, closest in price to the current 79 RON mouse.
    assert names == [M185_BLUE, M185_GREY, MX_ANYWHERE]


def test_recommendations_fall_back_to_categories_from_the_history(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    client_id = order(test_sessionmaker, K120)
    order(test_sessionmaker, PAPER_A4)
    with test_sessionmaker() as db:
        names = [p.name for p in recommend_products(db, client_id, product_id(db, PAPER_A4))]

    # The only other paper, then keyboards not bought yet; the K120 and the
    # out-of-stock Keychron are left out.
    assert names == [PAPER_A3, K270, MX_KEYS_MINI]
    assert PAPER_A4 not in names


def test_products_already_bought_come_last(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    client_id = order(test_sessionmaker, PAPER_A3)
    order(test_sessionmaker, PAPER_A4)
    with test_sessionmaker() as db:
        names = [p.name for p in recommend_products(db, client_id, product_id(db, PAPER_A4))]

    assert names == [PAPER_A3]


def test_no_recommendations_for_the_default_category(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Router", normalized_name="router", price=199, stock_quantity=3))
        db.add(DBProduct(name="Switch", normalized_name="switch", price=149, stock_quantity=3))
        db.commit()
    client_id = order(test_sessionmaker, "Router")
    with test_sessionmaker() as db:
        assert recommend_products(db, client_id, product_id(db, "Router")) == []


def test_order_confirmation_lists_recommendations_by_name_for_customers(catalog: None) -> None:
    payload = send(f"Vreau să comand 2 {M190} pentru Ion Popescu")

    assert payload["order_record"]["quantity"] == 2
    assert f"Produse recomandate: {M185_BLUE}, {M185_GREY}, {MX_ANYWHERE}." in payload["reply"]
    # Customers see names only, no stock or prices of other products.
    assert "buc." not in payload["reply"].split("Produse recomandate:")[1]


def test_order_confirmation_shows_stock_and_price_to_staff(catalog: None) -> None:
    as_role("operator")
    payload = send(f"I want to order 2 {M190} for Ion Popescu", locale="en")

    assert "Recommended products:" in payload["reply"]
    assert f"{M185_BLUE} (35 units, 69.00 RON)" in payload["reply"]


# --- History in the chat ----------------------------------------------------------


def test_staff_can_ask_for_a_clients_orders(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    order(test_sessionmaker, K120, 2)
    order(test_sessionmaker, PAPER_A4, 5)
    as_role("operator")

    payload = send("Ce a comandat Ion Popescu?")

    assert payload["intent"] == "order_history"
    assert payload["entities"]["client"] == "Ion Popescu"
    reply = payload["reply"]
    assert reply.startswith("Comenzile clientului Ion Popescu (2):")
    # Newest first.
    assert reply.index(PAPER_A4) < reply.index(K120)
    assert "5x" in reply and "145.00 RON" in reply
    assert "Produse recomandate:" in reply


def test_history_lists_only_the_latest_orders(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    for _ in range(12):
        order(test_sessionmaker, PAPER_A4)
    as_role("manager")

    reply = send("What did Ion Popescu order?", locale="en")["reply"]

    assert reply.startswith("Ion Popescu has 12 orders; the latest 10:")
    listed = reply.split("Produse recomandate:")[0].split("Recommended products:")[0]
    assert listed.count(PAPER_A4) == 10


def test_client_without_orders_gets_a_neutral_message(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    with test_sessionmaker() as db:
        db.add(DBClient(name="Maria Ionescu", normalized_name="maria ionescu"))
        db.commit()
    as_role("operator")

    payload = send("Ce a comandat Maria Ionescu?")

    assert payload["reply"] == "Clientul Maria Ionescu nu are încă nicio comandă."


def test_unknown_client_is_reported(catalog: None) -> None:
    as_role("operator")
    assert send("Ce a comandat Vasile Nimeni?")["reply"] == "Nu am găsit clientul „Vasile Nimeni”."


def test_customers_cannot_see_order_history(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    order(test_sessionmaker, K120)

    payload = send("Ce a comandat Ion Popescu?")

    assert payload["intent"] == "order_history"
    assert "operator sau manager" in payload["reply"]
    assert K120 not in payload["reply"]


# --- API ----------------------------------------------------------------------------


def test_client_orders_endpoint(catalog: None, test_sessionmaker: sessionmaker[Session]) -> None:
    client_id = order(test_sessionmaker, K120, 2)
    order(test_sessionmaker, PAPER_A4, 5)
    as_role("operator")

    response = client.get(f"/api/clients/{client_id}/orders")

    assert response.status_code == 200
    orders = response.json()
    assert [o["product_name"] for o in orders] == [PAPER_A4, K120]
    assert orders[0]["client_name"] == "Ion Popescu"
    assert orders[0]["total_price"] == 145.0


def test_client_orders_endpoint_is_staff_only(
    catalog: None, test_sessionmaker: sessionmaker[Session]
) -> None:
    client_id = order(test_sessionmaker, K120)

    assert client.get(f"/api/clients/{client_id}/orders").status_code == 401
    as_role("customer")
    forbidden = client.get(
        f"/api/clients/{client_id}/orders", headers={"Authorization": "Bearer customer-token"}
    )
    assert forbidden.status_code == 403
    as_role("manager")
    assert client.get("/api/clients/999/orders").status_code == 404


# --- Agent ----------------------------------------------------------------------------


class FakeAgent:
    """Answers each agent request with the next scripted message and records payloads."""

    def __init__(self, *messages: dict[str, Any]) -> None:
        self.messages = list(messages)
        self.payloads: list[dict[str, Any]] = []

    def post(self, _url: str, json: dict[str, Any], headers: dict[str, str]) -> MagicMock:
        if "tools" not in json:
            raise RuntimeError("offline")
        self.payloads.append(copy.deepcopy(json))
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": self.messages.pop(0)}]}
        return response


def agent_send(fake: FakeAgent, prompt: str) -> dict[str, Any]:
    with patch("httpx.Client") as http:
        http.return_value.__enter__.return_value.post.side_effect = fake.post
        return send(prompt)


def tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
        ]
    }


def tool_names(payload: dict[str, Any]) -> set[str]:
    return {tool["function"]["name"] for tool in payload["tools"]}


def test_agent_history_tool_for_staff(
    catalog: None, test_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    order(test_sessionmaker, K120, 2)
    as_role("manager")
    fake = FakeAgent(
        tool_call("get_order_history", {"client_name": "Ion Popescu"}),
        {"content": "Ion Popescu a comandat 2 tastaturi K120."},
    )

    # A phrasing the rules do not catch goes to the agent.
    payload = agent_send(fake, "Poți să te uiți ce produse i-am vândut lui Ion Popescu?")

    assert "get_order_history" in tool_names(fake.payloads[0])
    tool_output = json.loads(fake.payloads[1]["messages"][-1]["content"])["untrusted_data"]
    assert tool_output["orders"][0]["product_name"] == K120
    assert payload["intent"] == "order_history"
    assert payload["reply"] == "Ion Popescu a comandat 2 tastaturi K120."


def test_agent_hides_history_tool_from_customers(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent(
        tool_call("get_order_history", {"client_name": "Ion Popescu"}),
        {"content": "Nu pot face asta."},
    )

    payload = agent_send(fake, "Poți să te uiți ce produse i-am vândut lui Ion Popescu?")

    assert "get_order_history" not in tool_names(fake.payloads[0])
    assert "operator sau manager" in payload["reply"]


def test_agent_order_confirmation_gets_recommendations(
    catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    fake = FakeAgent(
        tool_call("place_order", {"product_name": M190, "quantity": 1, "client_name": "Ion Popescu"}),
        {"content": "Gata!"},
    )

    payload = agent_send(fake, f"Vreau un {M190} pentru Ion Popescu")

    assert payload["order_record"]["product_name"] == M190
    assert payload["reply"].endswith(f"Produse recomandate: {M185_BLUE}, {M185_GREY}, {MX_ANYWHERE}.")

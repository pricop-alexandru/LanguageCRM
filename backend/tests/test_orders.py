"""Tests for end-to-end order placement through chat (US-11)."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.conversation import ConversationStore, get_conversation_store
from app.database import Client as DBClient, Order as DBOrder, Product as DBProduct
from app.main import app
from app.nlp.llm_client import llm_extract_message, llm_polish_reply
from app.order_service import ORDER_STATUS_NEW, place_order

client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Use a fresh conversation store and deterministic fallback parser per test."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    store = ConversationStore(ttl_seconds=900)
    app.dependency_overrides[get_conversation_store] = lambda: store
    yield
    app.dependency_overrides.pop(get_conversation_store, None)


def send(
    prompt: str, conversation_id: str | None = None, locale: str = "ro"
) -> dict[str, Any]:
    body: dict[str, Any] = {"prompt": prompt, "locale": locale}
    if conversation_id is not None:
        body["conversation_id"] = conversation_id
    response = client.post("/api/command", json=body)
    assert response.status_code == 200
    return response.json()


def test_complete_order_creates_client_decrements_stock_and_confirms_with_total(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=10, price=2500.50))
        db.commit()

    payload = send("Creează o comandă de 3 laptopuri pentru Ion Popescu")

    assert payload["intent"] == "order"
    assert payload["order_ready"] is True
    assert payload["needs_clarification"] is False

    order_rec = payload["order_record"]
    assert order_rec is not None
    assert order_rec["product_name"] == "Laptopuri"
    assert order_rec["quantity"] == 3
    assert order_rec["unit_price"] == 2500.50
    assert order_rec["total_price"] == 7501.50
    assert order_rec["status"] == ORDER_STATUS_NEW
    assert order_rec["client_name"] == "Ion Popescu"

    client_rec = payload["client_record"]
    assert client_rec is not None
    assert client_rec["created"] is True
    assert client_rec["name"] == "Ion Popescu"

    assert f"#{order_rec['id']}" in payload["reply"]
    assert "7501.50 RON" in payload["reply"]
    assert ORDER_STATUS_NEW in payload["reply"]

    with test_sessionmaker() as db:
        stored_product = db.query(DBProduct).one()
        assert stored_product.stock_quantity == 7

        stored_client = db.query(DBClient).one()
        assert stored_client.name == "Ion Popescu"

        stored_order = db.query(DBOrder).one()
        assert stored_order.id == order_rec["id"]
        assert stored_order.client_id == stored_client.id
        assert stored_order.product_id == stored_product.id
        assert stored_order.quantity == 3
        assert stored_order.total_price == 7501.50
        assert stored_order.status == ORDER_STATUS_NEW


def test_complete_order_reuses_existing_client_without_duplicate(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        existing = DBClient(
            name="Ion Popescu",
            normalized_name="ion popescu",
            phone="+40722111222",
            email="ion@example.com",
        )
        db.add(existing)
        db.add(DBProduct(name="Monitoare", stock_quantity=5, price=800.0))
        db.commit()
        existing_id = existing.id

    payload = send("Creează o comandă de 2 monitoare pentru Ion Popescu")

    assert payload["order_record"] is not None
    assert payload["order_record"]["client_id"] == existing_id
    assert payload["order_record"]["total_price"] == 1600.0
    assert payload["client_record"]["created"] is False

    with test_sessionmaker() as db:
        assert db.query(DBClient).count() == 1
        assert db.query(DBOrder).count() == 1
        assert db.query(DBProduct).one().stock_quantity == 3


def test_complete_order_in_english_locale(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptops", stock_quantity=6, price=1200.0))
        db.commit()

    payload = send("Create an order of 2 laptops for John Doe", locale="en")

    order_rec = payload["order_record"]
    assert order_rec is not None
    assert order_rec["total_price"] == 2400.0
    assert order_rec["status"] == ORDER_STATUS_NEW
    assert f"Order #{order_rec['id']}" in payload["reply"]
    assert "2400.00 RON" in payload["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBProduct).one().stock_quantity == 4


def test_multi_turn_clarification_completes_order_autonomously(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Tastaturi", stock_quantity=8, price=150.0))
        db.commit()

    first = send("Vreau să comand tastaturi")
    assert first["needs_clarification"] is True
    assert first["order_record"] is None

    second = send("4", first["conversation_id"])
    assert second["needs_clarification"] is True
    assert second["missing_fields"] == ["client"]
    assert second["order_record"] is None

    third = send("Maria Ionescu", first["conversation_id"])
    assert third["needs_clarification"] is False
    assert third["order_record"] is not None
    assert third["order_record"]["quantity"] == 4
    assert third["order_record"]["total_price"] == 600.0
    assert third["order_record"]["status"] == ORDER_STATUS_NEW
    assert f"#{third['order_record']['id']}" in third["reply"]
    assert "600.00 RON" in third["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBProduct).one().stock_quantity == 4
        assert db.query(DBClient).count() == 1
        assert db.query(DBOrder).count() == 1


def test_order_with_insufficient_stock_does_not_create_order_or_client(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=2, price=3000.0))
        db.commit()

    payload = send("Creează o comandă de 5 laptopuri pentru Ion Popescu")

    assert payload["intent"] == "order"
    assert payload["order_record"] is None
    assert payload["client_record"] is None
    assert "Stoc insuficient" in payload["reply"]
    assert "2" in payload["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBProduct).one().stock_quantity == 2
        assert db.query(DBClient).count() == 0
        assert db.query(DBOrder).count() == 0


def test_order_with_unknown_product_leaves_db_unchanged(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    payload = send("Creează o comandă de 2 imprimante pentru Ion Popescu")

    assert payload["order_record"] is None
    assert payload["client_record"] is None
    assert "nu există în catalog" in payload["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBClient).count() == 0
        assert db.query(DBOrder).count() == 0


def test_order_client_identity_conflict_rolls_back_stock(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(
            DBClient(
                name="Ion Popescu",
                normalized_name="ion popescu",
                phone="+40722111222",
                email="ion@example.com",
            )
        )
        db.add(
            DBClient(
                name="Maria Ionescu",
                normalized_name="maria ionescu",
                phone="+40733999888",
                email="maria@example.com",
            )
        )
        db.add(DBProduct(name="Laptopuri", stock_quantity=5, price=2000.0))
        db.commit()

    payload = send(
        "Creează o comandă de 2 laptopuri pentru Ion Popescu, telefon 0733999888"
    )

    assert payload["order_record"] is None
    assert "aparțin deja altui client" in payload["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBProduct).one().stock_quantity == 5
        assert db.query(DBOrder).count() == 0


def test_place_order_rejects_nonpositive_quantity(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=5, price=1000.0))
        db.commit()
        with pytest.raises(ValueError, match="positive integer"):
            place_order(
                db, product_name="Laptopuri", quantity=0, client_name="Ion Popescu"
            )


def test_singular_product_matches_plural_catalog_entry(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=4, price=2000.0))
        db.add(DBProduct(name="Monitoare", stock_quantity=3, price=700.0))
        db.commit()

    payload = send("Vreau să comand un laptop pentru Radu Popa")
    assert payload["order_record"] is not None
    assert payload["order_record"]["product_name"] == "Laptopuri"
    assert payload["order_record"]["quantity"] == 1
    assert payload["order_record"]["total_price"] == 2000.0

    payload2 = send("Vreau să comand un monitor pentru Radu Popa")
    assert payload2["order_record"] is not None
    assert payload2["order_record"]["product_name"] == "Monitoare"


def test_llm_extract_message_parses_fenced_json_and_handles_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_CHAT_MODEL", "nvidia/nemotron-3.5-lightning:free")

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '```json\n{"intent": "order", "product": "Laptopuri", "quantity": 2, "client": "Radu Popa"}\n```'
                }
            }
        ]
    }
    with patch("app.nlp.llm_client.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_response
        parsed = llm_extract_message(
            "sal, as vrea doua din laptopurile alea, ma cheama Radu Popa",
            ["Laptopuri", "Monitoare"],
        )

    assert parsed is not None
    assert parsed.intent == "order"
    assert parsed.entities.product == "Laptopuri"
    assert parsed.entities.quantity == 2
    assert parsed.entities.client == "Radu Popa"
    assert parsed.source == "openrouter"

    with patch("app.nlp.llm_client.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = (
            httpx.TimeoutException("Timed out")
        )
        assert llm_extract_message("vreau un laptop", ["Laptopuri"]) is None


def test_llm_polish_reply_enforces_required_fact_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    good_response = MagicMock()
    good_response.raise_for_status.return_value = None
    good_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": "Super, Radu! Comanda #1 este plasată (status Nouă), totalul fiind 5000.00 RON."
                }
            }
        ]
    }
    with patch("app.nlp.llm_client.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = good_response
        polished = llm_polish_reply(
            "vreau 2 laptopuri",
            "Comanda #1 ...",
            "ro",
            required_tokens=("#1", "5000.00", "Nouă"),
        )
    assert polished is not None
    assert "#1" in polished and "5000.00" in polished

    # Missing required order total -> rejected so caller keeps deterministic reply
    bad_response = MagicMock()
    bad_response.raise_for_status.return_value = None
    bad_response.json.return_value = {
        "choices": [{"message": {"content": "Comanda a fost plasată cu succes!"}}]
    }
    with patch("app.nlp.llm_client.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = bad_response
        rejected = llm_polish_reply(
            "vreau 2 laptopuri",
            "Comanda #1 ...",
            "ro",
            required_tokens=("#1", "5000.00", "Nouă"),
        )
    assert rejected is None


def test_list_products_standalone_and_during_clarification(
    test_sessionmaker: sessionmaker[Session],
) -> None:
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=10, price=2500.0))
        db.add(DBProduct(name="Monitoare", stock_quantity=5, price=800.0))
        db.commit()

    # Standalone catalog questions
    for question in ("ce produse pot sa comand?", "pai ce produse ai?"):
        res = send(question)
        assert res["intent"] == "list_products"
        assert "Laptopuri (10 buc., 2500.00 RON)" in res["reply"]
        assert "Monitoare (5 buc., 800.00 RON)" in res["reply"]

    # Asking for products mid-clarification answers with the catalog and keeps the pending order
    start = send("Vreau să comand")
    assert start["needs_clarification"] is True
    cid = start["conversation_id"]

    listed = send("nu cunosc produsele pe care le ai", cid)
    assert listed["intent"] == "list_products"
    assert "Laptopuri" in listed["reply"]

    # User picks a product + quantity and continues the order
    picked = send("2 laptopuri pentru Radu Popa", cid)
    assert picked["intent"] == "order"
    assert picked["order_record"] is not None
    assert picked["order_record"]["product_name"] == "Laptopuri"
    assert picked["order_record"]["quantity"] == 2
    assert picked["order_record"]["total_price"] == 5000.0


def test_conversational_agent_tool_calling_places_order_and_keeps_history(
    test_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=5, price=2500.0))
        db.commit()

    tool_call_resp = MagicMock()
    tool_call_resp.raise_for_status.return_value = None
    tool_call_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "place_order",
                                "arguments": '{"product_name": "Laptopuri", "quantity": 1, "client_name": "Gigi"}',
                            },
                        }
                    ],
                }
            }
        ]
    }
    final_resp = MagicMock()
    final_resp.raise_for_status.return_value = None
    final_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": "Comanda #1 pentru Gigi (1x Laptopuri, 2500.00 RON, status Nouă) a fost plasată!",
                }
            }
        ]
    }

    with patch("app.agent.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = [
            tool_call_resp,
            final_resp,
        ]
        res = send("vreau un laptop, sunt Gigi")

    assert res["source"] == "openrouter"
    assert res["intent"] == "order"
    assert res["order_record"] is not None
    assert res["order_record"]["client_name"] == "Gigi"
    assert res["order_record"]["total_price"] == 2500.0
    assert "#1" in res["reply"]

    with test_sessionmaker() as db:
        assert db.query(DBProduct).one().stock_quantity == 4
        assert db.query(DBOrder).count() == 1


def test_conversational_agent_timeout_falls_back_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with (
        patch("app.agent.httpx.Client") as mock_agent_http,
        patch("app.nlp.llm_client.httpx.Client") as mock_llm_http,
        patch("app.nlp.parser.httpx.Client") as mock_decider_http,
    ):
        mock_agent_http.return_value.__enter__.return_value.post.side_effect = (
            httpx.TimeoutException("timeout")
        )
        mock_llm_http.return_value.__enter__.return_value.post.side_effect = (
            httpx.TimeoutException("timeout")
        )
        mock_decider_http.return_value.__enter__.return_value.post.side_effect = (
            httpx.TimeoutException("timeout")
        )
        res = send("Salut!")

    assert res["intent"] == "greeting"
    assert res["source"] == "fallback"

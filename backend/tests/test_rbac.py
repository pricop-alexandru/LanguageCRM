"""Tests for conversational TOTP RBAC, signed role tokens, and endpoint permissions (US-19)."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.auth import (
    build_otpauth_uri,
    compute_totp,
    generate_totp_secret,
    issue_role_token,
    verify_totp,
)
from app.conversation import ConversationStore, get_conversation_store
from app.database import Client as DBClient, Product as DBProduct
from app.locales import detect_locale
from app.main import app

client = TestClient(app)

OP_SECRET = "JBSWY3DPEHPK3PXP"
MGR_SECRET = "JBSWY3DPEHPK3PXQ"


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Use a fresh conversation store, deterministic local parsing, and fixed TOTP secrets."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPERATOR_TOTP_SECRET", OP_SECRET)
    monkeypatch.setenv("MANAGER_TOTP_SECRET", MGR_SECRET)
    monkeypatch.setenv("RBAC_SECRET_KEY", "test-signing-secret")
    store = ConversationStore(ttl_seconds=900)
    app.dependency_overrides[get_conversation_store] = lambda: store
    yield
    app.dependency_overrides.pop(get_conversation_store, None)


def test_totp_rfc6238_and_otpauth_uri() -> None:
    # RFC 6238 test vector (SHA1, secret = "12345678901234567890" -> Base32 GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ)
    rfc_secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert compute_totp(rfc_secret, for_time=59, digits=8) == "94287082"

    now = 1_700_000_010.0
    code = compute_totp(MGR_SECRET, for_time=now)
    assert len(code) == 6 and code.isdigit()
    assert verify_totp("manager", code, for_time=now) is True
    # Supports space/hyphen formatting from authenticator apps and +-1 step clock skew
    assert verify_totp("manager", f"{code[:3]} {code[3:]}", for_time=now + 30) is True
    assert verify_totp("manager", code, for_time=now + 90) is False
    assert verify_totp("manager", "12345", for_time=now) is False
    assert verify_totp("manager", "abcdef", for_time=now) is False

    generated = generate_totp_secret()
    assert len(generated) == 32
    uri = build_otpauth_uri("manager", secret=MGR_SECRET)
    assert uri.startswith("otpauth://totp/LanguageCRM%3Amanager?")
    assert f"secret={MGR_SECRET}" in uri


def test_unauthenticated_protected_endpoints_return_401() -> None:
    assert client.get("/api/clients").status_code == 401
    assert (
        client.post(
            "/api/clients/resolve",
            json={"name": "Ion Popescu", "phone": "0722123456", "email": "ion@exemplu.ro"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/products",
            json={"name": "Monitor", "price": 800, "stock_quantity": 5, "category": "Monitoare"},
        ).status_code
        == 401
    )
    assert client.get("/api/products").status_code == 200


def test_invalid_or_tampered_bearer_token_returns_401() -> None:
    for header in ("Bearer invalid-token", "Basic abc", "Bearer a.b.c"):
        assert (
            client.get("/api/clients", headers={"Authorization": header}).status_code
            == 401
        )
        assert (
            client.post(
                "/api/command",
                json={"prompt": "Salut!"},
                headers={"Authorization": header},
            ).status_code
            == 401
        )

    expired_token = issue_role_token("manager", ttl_seconds=-10)
    assert (
        client.get(
            "/api/clients", headers={"Authorization": f"Bearer {expired_token}"}
        ).status_code
        == 401
    )


def test_two_turn_conversational_manager_totp_elevation() -> None:
    ask = client.post(
        "/api/command",
        json={"prompt": "I am manager", "locale": "en"},
    )
    assert ask.status_code == 200
    ask_body = ask.json()
    assert ask_body["intent"] == "auth"
    assert ask_body["role"] == "customer"
    assert ask_body["needs_clarification"] is True
    assert ask_body["auth_token"] is None
    assert "6-digit" in ask_body["reply"]

    cid = ask_body["conversation_id"]
    code = compute_totp(MGR_SECRET)
    verify = client.post(
        "/api/command",
        json={"prompt": f"{code[:3]} {code[3:]}", "locale": "en", "conversation_id": cid},
    )
    assert verify.status_code == 200
    payload = verify.json()
    assert payload["intent"] == "auth"
    assert payload["role"] == "manager"
    assert payload["needs_clarification"] is False
    token = payload["auth_token"]
    assert token

    headers = {"Authorization": f"Bearer {token}"}
    assert (
        client.post(
            "/api/products",
            json={"name": "Monitor 24", "price": 800, "stock_quantity": 5, "category": "Monitoare"},
            headers=headers,
        ).status_code
        == 201
    )
    assert client.get("/api/clients", headers=headers).status_code == 200


def test_one_turn_operator_totp_elevation_and_permissions() -> None:
    code = compute_totp(OP_SECRET)
    elevate = client.post(
        "/api/command",
        json={"prompt": f"sunt operator, cod {code}", "locale": "ro"},
    )
    assert elevate.status_code == 200
    payload = elevate.json()
    assert payload["intent"] == "auth"
    assert payload["role"] == "operator"
    token = payload["auth_token"]
    assert token

    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/clients", headers=headers).status_code == 200
    assert (
        client.post(
            "/api/clients/resolve",
            json={"name": "Ion Popescu", "phone": "0722123456", "email": "ion@exemplu.ro"},
            headers=headers,
        ).status_code
        == 200
    )
    # Operators cannot create products (manager-only).
    assert (
        client.post(
            "/api/products",
            json={"name": "Monitor", "price": 800, "stock_quantity": 5, "category": "Monitoare"},
            headers=headers,
        ).status_code
        == 403
    )


def test_invalid_totp_retries_and_abandonment_or_cancel() -> None:
    ask = client.post(
        "/api/command",
        json={"prompt": "sunt manager", "locale": "ro"},
    ).json()
    cid = ask["conversation_id"]

    # 3 wrong codes abandon the challenge
    for attempt in range(2):
        bad = client.post(
            "/api/command",
            json={"prompt": "000000", "locale": "ro", "conversation_id": cid},
        ).json()
        assert bad["role"] == "customer"
        assert bad["needs_clarification"] is True
        assert bad["auth_token"] is None

    abandoned = client.post(
        "/api/command",
        json={"prompt": "999999", "locale": "ro", "conversation_id": cid},
    ).json()
    assert abandoned["role"] == "customer"
    assert abandoned["needs_clarification"] is False
    assert "anulata" in abandoned["reply"].lower() or "anulată" in abandoned["reply"].lower()

    # Cancelling a pending TOTP prompt works cleanly
    ask2 = client.post(
        "/api/command",
        json={"prompt": "I am operator", "locale": "en"},
    ).json()
    cancelled = client.post(
        "/api/command",
        json={"prompt": "cancel", "locale": "en", "conversation_id": ask2["conversation_id"]},
    ).json()
    assert cancelled["role"] == "customer"
    assert cancelled["needs_clarification"] is False


def test_conversational_logout_resets_role_and_clears_token() -> None:
    code = compute_totp(MGR_SECRET)
    elevate = client.post(
        "/api/command",
        json={"prompt": f"I am manager, code {code}", "locale": "en"},
    ).json()
    headers = {"Authorization": f"Bearer {elevate['auth_token']}"}

    logout = client.post(
        "/api/command",
        json={
            "prompt": "logout",
            "locale": "en",
            "conversation_id": elevate["conversation_id"],
        },
        headers=headers,
    )
    assert logout.status_code == 200
    body = logout.json()
    assert body["intent"] == "auth"
    assert body["role"] == "customer"
    assert body["auth_token"] == ""


def test_customer_cannot_add_client_in_chat_and_agent_omits_tool(
    test_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forbidden = client.post(
        "/api/command",
        json={
            "prompt": "Adaugă clientul Ion Popescu cu telefonul 0722123456 și email ion@exemplu.ro",
            "locale": "ro",
        },
    )
    assert forbidden.status_code == 200
    assert forbidden.json()["role"] == "customer"
    assert "operator sau manager" in forbidden.json()["reply"].lower()
    with test_sessionmaker() as db:
        assert db.query(DBClient).count() == 0

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with test_sessionmaker() as db:
        db.add(DBProduct(name="Laptopuri", stock_quantity=5, price=2500.0))
        db.commit()

    captured_payloads: list[dict[str, Any]] = []
    reply_resp = MagicMock()
    reply_resp.raise_for_status.return_value = None
    reply_resp.json.return_value = {
        "choices": [{"message": {"content": "Nu pot înregistra clienți în rolul customer."}}]
    }

    def fake_post(_url: str, json: dict[str, Any], headers: dict[str, str]) -> MagicMock:
        captured_payloads.append(json)
        return reply_resp

    with patch("app.agent.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = fake_post
        res = client.post("/api/command", json={"prompt": "Salut"})

    assert res.status_code == 200
    tool_names = [t["function"]["name"] for t in captured_payloads[0]["tools"]]
    assert "create_client" not in tool_names
    assert "list_products" in tool_names
    assert "place_order" in tool_names


def test_auto_language_detection_and_typo_tolerant_role_matching() -> None:
    assert detect_locale("I am a maanger") == "en"
    assert detect_locale("sunt manager") == "ro"
    assert detect_locale("Bună ziua!") == "ro"
    assert detect_locale("123456", fallback="en") == "en"

    # Omitting 'locale' auto-detects English and handles the 'maanger' typo
    ask_en = client.post("/api/command", json={"prompt": "I am a maanger"})
    assert ask_en.status_code == 200
    ask_body = ask_en.json()
    assert ask_body["needs_clarification"] is True
    assert "Enter the 6-digit code" in ask_body["reply"]

    # Follow-up numeric TOTP code without 'locale' preserves the detected English locale
    code = compute_totp(MGR_SECRET)
    verify_en = client.post(
        "/api/command",
        json={"prompt": code, "conversation_id": ask_body["conversation_id"]},
    )
    assert verify_en.status_code == 200
    assert verify_en.json()["role"] == "manager"
    assert "Your role is now manager." in verify_en.json()["reply"]

    # Romanian input without 'locale' replies in Romanian
    ask_ro = client.post("/api/command", json={"prompt": "sunt opertaor"})
    assert ask_ro.status_code == 200
    assert "Introdu codul din 6 cifre" in ask_ro.json()["reply"]

"""Conversational tool-calling CRM agent powered by OpenRouter free models."""

import json
import logging
import os
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.client_service import (
    ClientIdentityConflictError,
    MissingClientDetailsError,
    resolve_or_create_client,
)
from app.conversation import ConversationState
from app.database import Product
from app.inventory_service import find_product_by_name
from app.order_service import (
    InsufficientStockError,
    OrderProcessingError,
    ProductNotFoundError,
    place_order,
)
from app.schemas import (
    ClientRecord,
    ClientResolutionResponse,
    CommandResponse,
    ExtractedEntities,
    IntentType,
    OrderRecord,
    Role,
)

logger = logging.getLogger(__name__)

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_AGENT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
AGENT_TIMEOUT_SECONDS = 12.0
MAX_TOOL_ROUNDS = 4
MAX_HISTORY_MESSAGES = 20

SYSTEM_PROMPT = (
    "You are the autonomous conversational sales assistant for LanguageCRM.\n"
    "Guidelines:\n"
    "- Always reply naturally, concisely, and politely in the EXACT language the user writes in "
    "(Romanian or English). Never repeat greetings unnecessarily in follow-up turns.\n"
    "- You have tools to browse the product catalog (list_products), check stock for a product "
    "(check_stock), place an order (place_order), and register a client (create_client).\n"
    "- NEVER invent products, stock counts, prices, or order numbers. Always call the appropriate tool.\n"
    "- Before calling place_order, ensure you know the product, positive integer quantity, and client name. "
    "Treat singular requests like 'un laptop', 'o tastatură', or 'a laptop' as quantity = 1 without asking again. "
    "If any of those is missing, ask naturally for only what is missing. Accept whatever name the user gives "
    "(even a single name or nickname) without refusing.\n"
    "- When place_order succeeds, clearly confirm the order number (#id), product, quantity, total in RON, "
    "and status ('Nouă').\n"
    "- If the user asks something off-topic (e.g. cooking recipes, general trivia), politely explain in their "
    "language that you are the LanguageCRM assistant and can help with products, stock, orders, and clients."
)

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": "List all products in the catalog with their current stock quantity and unit price in RON.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_stock",
            "description": "Check current stock quantity and price for a specific product.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_name": {
                        "type": "string",
                        "description": "Name of the product to check.",
                    }
                },
                "required": ["product_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "place_order",
            "description": (
                "Place a complete order: verifies stock, decrements inventory atomically, "
                "reuses or creates the client, and saves the order with status 'Nouă'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_name": {"type": "string", "description": "Product name to order."},
                    "quantity": {"type": "integer", "description": "Positive integer quantity to order."},
                    "client_name": {"type": "string", "description": "Client name for the order."},
                    "phone": {"type": "string", "description": "Optional client phone number."},
                    "email": {"type": "string", "description": "Optional client email address."},
                },
                "required": ["product_name", "quantity", "client_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_client",
            "description": "Register a new client (requires name, phone number, and email) or reuse an existing one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Client full name."},
                    "phone": {"type": "string", "description": "Client phone number."},
                    "email": {"type": "string", "description": "Client email address."},
                },
                "required": ["name", "phone", "email"],
            },
        },
    },
]


def _execute_tool(
    name: str,
    arguments: dict[str, Any],
    db: Session,
    state: ConversationState,
    role: Role = "customer",
) -> tuple[dict[str, Any], IntentType | None, ExtractedEntities | None, OrderRecord | None, ClientResolutionResponse | None]:
    """Execute one deterministic CRM tool against SQLite and return structured JSON output."""
    if name == "list_products":
        products = db.query(Product).order_by(Product.id.asc()).all()
        return (
            {
                "products": [
                    {
                        "name": p.name,
                        "stock_quantity": p.stock_quantity,
                        "price_ron": float(p.price or 0.0),
                    }
                    for p in products
                ]
            },
            "list_products",
            None,
            None,
            None,
        )

    if name == "check_stock":
        product_name = str(arguments.get("product_name") or "").strip()
        product = find_product_by_name(db, product_name)
        entities = ExtractedEntities(product=product.name if product else product_name or None)
        if product is None:
            return (
                {"found": False, "product_name": product_name},
                "stock_query",
                entities,
                None,
                None,
            )
        return (
            {
                "found": True,
                "name": product.name,
                "stock_quantity": product.stock_quantity,
                "price_ron": float(product.price or 0.0),
            },
            "stock_query",
            entities,
            None,
            None,
        )

    if name == "place_order":
        product_name = str(arguments.get("product_name") or "").strip()
        client_name = str(arguments.get("client_name") or "").strip()
        phone = arguments.get("phone")
        email = arguments.get("email")
        try:
            quantity = int(arguments.get("quantity", 0))
        except (TypeError, ValueError):
            quantity = 0

        entities = ExtractedEntities(
            product=product_name or None,
            quantity=quantity if quantity > 0 else None,
            client=client_name or None,
            phone=str(phone) if phone else None,
            email=str(email) if email else None,
        )
        if not product_name or not client_name or quantity <= 0:
            return (
                {"ok": False, "error": "product_name, positive quantity, and client_name are required"},
                "order",
                entities,
                None,
                None,
            )
        try:
            result = place_order(
                db,
                product_name=product_name,
                quantity=quantity,
                client_name=client_name,
                phone=str(phone) if phone else None,
                email=str(email) if email else None,
            )
        except ProductNotFoundError as exc:
            return (
                {"ok": False, "error": "product_not_found", "product_name": exc.product_name},
                "order",
                entities,
                None,
                None,
            )
        except InsufficientStockError as exc:
            return (
                {
                    "ok": False,
                    "error": "insufficient_stock",
                    "product_name": exc.product_name,
                    "requested": exc.requested,
                    "available": exc.available,
                },
                "order",
                entities,
                None,
                None,
            )
        except ClientIdentityConflictError as exc:
            return (
                {"ok": False, "error": "client_conflict", "detail": str(exc)},
                "order",
                entities,
                None,
                None,
            )
        except OrderProcessingError:
            return (
                {
                    "ok": False,
                    "error": "order_processing_failed",
                    "detail": "The database was busy; nothing was changed. Ask the user to retry.",
                },
                "order",
                entities,
                None,
                None,
            )

        order = result.order
        stored_client = result.client
        state.client = stored_client.name
        order_record = OrderRecord(
            id=order.id,
            client_id=order.client_id,
            client_name=stored_client.name,
            product_id=order.product_id,
            product_name=order.product_name,
            quantity=order.quantity,
            unit_price=order.unit_price,
            total_price=order.total_price,
            status=order.status,
            created_at=order.created_at,
        )
        client_record = ClientResolutionResponse(
            **ClientRecord.model_validate(stored_client).model_dump(),
            created=result.client_created,
        )
        return (
            {
                "ok": True,
                "order_id": order.id,
                "client_name": stored_client.name,
                "client_created": result.client_created,
                "product_name": order.product_name,
                "quantity": order.quantity,
                "unit_price_ron": order.unit_price,
                "total_price_ron": order.total_price,
                "status": order.status,
            },
            "order",
            ExtractedEntities(
                product=order.product_name,
                quantity=order.quantity,
                client=stored_client.name,
                phone=stored_client.phone,
                email=stored_client.email,
            ),
            order_record,
            client_record,
        )

    if name == "create_client":
        if role not in ("operator", "manager"):
            return (
                {
                    "ok": False,
                    "error": "forbidden",
                    "detail": "Operator or manager role required to register clients directly",
                },
                "add_client",
                None,
                None,
                None,
            )
        client_name = str(arguments.get("name") or "").strip()
        phone = str(arguments.get("phone") or "").strip() or None
        email = str(arguments.get("email") or "").strip() or None
        entities = ExtractedEntities(client=client_name or None, phone=phone, email=email)
        try:
            res = resolve_or_create_client(
                db, client_name or None, phone, email, require_name_match=True
            )
        except (ClientIdentityConflictError, MissingClientDetailsError) as exc:
            return ({"ok": False, "error": str(exc)}, "add_client", entities, None, None)

        if res is None:
            return ({"ok": False, "error": "Client name is required"}, "add_client", entities, None, None)

        stored, created = res
        state.client = stored.name
        client_record = ClientResolutionResponse(
            **ClientRecord.model_validate(stored).model_dump(),
            created=created,
        )
        return (
            {
                "ok": True,
                "id": stored.id,
                "name": stored.name,
                "phone": stored.phone,
                "email": stored.email,
                "created": created,
            },
            "add_client",
            ExtractedEntities(client=stored.name, phone=stored.phone, email=stored.email),
            None,
            client_record,
        )

    return ({"error": f"Unknown tool: {name}"}, None, None, None, None)


def run_agent_turn(
    prompt: str,
    state: ConversationState,
    db: Session,
    role: Role = "customer",
) -> CommandResponse | None:
    """Run one conversational turn with tool calling via OpenRouter.

    Returns None if OPENROUTER_API_KEY is unset or if the upstream call fails,
    allowing the caller to fall back to the deterministic dialogue engine.
    """
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return None

    model = (
        os.getenv("OPENROUTER_CHAT_MODEL", DEFAULT_AGENT_MODEL).strip()
        or DEFAULT_AGENT_MODEL
    )

    allowed_tools = (
        TOOLS
        if role in ("operator", "manager")
        else [t for t in TOOLS if t["function"]["name"] != "create_client"]
    )
    role_system_prompt = f"{SYSTEM_PROMPT}\nCurrent user role: {role}."

    working_messages: list[dict[str, Any]] = [
        {"role": "system", "content": role_system_prompt},
        *state.messages[-MAX_HISTORY_MESSAGES:],
        {"role": "user", "content": prompt},
    ]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    detected_intent: IntentType = "unknown"
    detected_entities = ExtractedEntities(client=state.client)
    order_record: OrderRecord | None = None
    client_record: ClientResolutionResponse | None = None
    final_reply: str | None = None

    try:
        with httpx.Client(timeout=AGENT_TIMEOUT_SECONDS) as http:
            for _ in range(MAX_TOOL_ROUNDS):
                payload: dict[str, Any] = {
                    "model": model,
                    "temperature": 0.3,
                    "max_tokens": 450,
                    "reasoning": {"effort": "none"},
                    "tools": allowed_tools,
                    "messages": working_messages,
                }
                response = http.post(OPENROUTER_CHAT_URL, json=payload, headers=headers)
                response.raise_for_status()
                msg = response.json()["choices"][0]["message"]
                tool_calls = msg.get("tool_calls") or []

                if not tool_calls:
                    final_reply = (msg.get("content") or "").strip()
                    break

                working_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )
                for call in tool_calls:
                    fn = call.get("function") or {}
                    tool_name = fn.get("name", "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except json.JSONDecodeError:
                        parsed_args = {}

                    tool_out, t_intent, t_entities, t_order, t_client = _execute_tool(
                        tool_name, parsed_args, db, state, role=role
                    )
                    if t_intent is not None:
                        detected_intent = t_intent
                    if t_entities is not None:
                        detected_entities = t_entities
                    if t_order is not None:
                        order_record = t_order
                    if t_client is not None:
                        client_record = t_client

                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "name": tool_name,
                            "content": json.dumps(tool_out, ensure_ascii=False),
                        }
                    )
    except Exception as exc:
        logger.warning("OpenRouter agent turn failed (%s); falling back to deterministic flow.", exc)
        return None

    if not final_reply:
        return None

    state.messages.append({"role": "user", "content": prompt})
    state.messages.append({"role": "assistant", "content": final_reply})
    if len(state.messages) > MAX_HISTORY_MESSAGES:
        state.messages = state.messages[-MAX_HISTORY_MESSAGES:]

    return CommandResponse(
        received_prompt=prompt,
        intent=detected_intent,
        confidence=0.95,
        entities=detected_entities,
        source="openrouter",
        reply=final_reply,
        needs_clarification=False,
        missing_fields=[],
        order_ready=order_record is not None,
        client_record=client_record,
        order_record=order_record,
        role=role,
    )

"""Multi-turn dialogue handling: asks for missing details (US-04) and creates clients (US-05).

The dialogue layer sits between the HTTP endpoint and the NLP parser. It keeps
per-conversation context in the conversation store:

* the client the user identified as (in any message), applied to later requests;
* a pending request, while the chatbot asks a targeted question for the slots
  that are still missing. Follow-up answers are merged into it until complete.

Conversation state only lives in memory. Completed stock queries read inventory
from the database without modifying it, and the only database write is creating a
client once an "add client" request has a valid name, phone number and email.
"""

import difflib
import re
from typing import Literal

from sqlalchemy.orm import Session

from app.agent import MAX_HISTORY_MESSAGES, run_agent_turn
from app.guardrails import ContactVault, redact_for_role
from app.auth import StaffRole, issue_role_token, verify_totp
from app.client_service import ClientIdentityConflictError, resolve_or_create_client
from app.conversation import ConversationState, ConversationStore, PendingRequest
from app.history_service import STAFF_ROLES, order_history_reply, with_recommendations
from app.inventory_service import (
    catalog_items,
    find_matching_products,
    find_product_by_name,
    match_choice,
    list_product_names,
    list_products_reply,
    stock_query_reply,
)
from app.locales import DEFAULT_LOCALE, detect_locale, get_messages, normalize_locale
from app.nlp.contact import extract_email, extract_phone, strip_contact_details
from app.nlp.fallback import (
    extract_bare_name,
    extract_client_answer,
    extract_client_name,
    extract_order_history_client,
    extract_slot_answer,
    fallback_parse_message,
    is_cancel_request,
)
from app.nlp.normalizer import strip_diacritics
from app.nlp.parser import format_reply, parse_message
from app.order_service import (
    InsufficientStockError,
    OrderProcessingError,
    ProductNotFoundError,
    place_order,
)
from app.safety import SafetyVerdict, check_message
from app.stock_offer import build_stock_offer, choose_from_offer
from app.schemas import (
    ClientRecord,
    ClientResolutionResponse,
    CommandResponse,
    ExtractedEntities,
    IntentType,
    OrderRecord,
    ParsedMessage,
    Role,
    SlotName,
)

REQUIRED_SLOTS: dict[str, tuple[SlotName, ...]] = {
    # The client is asked for last; it is filled automatically if named earlier.
    "order": ("product", "quantity", "client"),
    "stock_query": ("product",),
    # A new client needs all three details before anything is written (US-05).
    "add_client": ("client", "phone", "email"),
}
MAX_CLARIFICATION_ATTEMPTS = 3


def missing_slots(intent: IntentType, entities: ExtractedEntities) -> list[SlotName]:
    """Return the required slots that are still empty for the given intent."""
    return [slot for slot in REQUIRED_SLOTS.get(intent, ()) if getattr(entities, slot) is None]


def format_clarification(
    intent: IntentType, missing: list[SlotName], entities: ExtractedEntities, locale: str
) -> str:
    """Build a localized question asking for exactly the missing slots."""
    replies = get_messages(locale)
    if intent == "stock_query":
        return replies["clarify_stock_product"]
    if intent == "add_client":
        return _format_client_clarification(missing, entities, locale)
    # Ask for what is being ordered first, then who it is for.
    details = [slot for slot in missing if slot != "client"]
    if not details:
        return replies["clarify_order_client"].format(
            quantity=entities.quantity, product=entities.product
        )
    if details == ["quantity"]:
        return replies["clarify_order_quantity"].format(product=entities.product)
    if details == ["product"]:
        return replies["clarify_order_product"].format(quantity=entities.quantity)
    return replies["clarify_order_product_and_quantity"]


def _format_client_clarification(
    missing: list[SlotName], entities: ExtractedEntities, locale: str
) -> str:
    """Ask for the missing details of a new client."""
    replies = get_messages(locale)
    if len(missing) == 1:
        # The name is asked for alone only when it is the one thing missing,
        # so {client} is always known in the phone/email questions.
        key = "clarify_client_name" if missing[0] == "client" else f"clarify_client_{missing[0]}"
        return replies[key].format(client=entities.client)
    fields = [replies[f"field_{slot}"] for slot in missing]
    listed = ", ".join(fields[:-1]) + replies["list_and"] + fields[-1]
    return replies["clarify_client_details"].format(fields=listed)


def _invalid_contact_reply(prompt: str, missing: list[SlotName], locale: str) -> tuple[str, set[SlotName]]:
    """Describe phone numbers/emails in ``prompt`` that were needed but are not valid.

    Returns the reply text (empty if nothing was invalid) and the affected slots.
    """
    replies = get_messages(locale)
    parts: list[str] = []
    invalid: set[SlotName] = set()
    checks = (("phone", extract_phone, "invalid_phone"), ("email", extract_email, "invalid_email"))
    for slot, extract, reply_key in checks:
        if slot in missing:
            valid, raw = extract(prompt)
            if valid is None and raw is not None:
                parts.append(replies[reply_key].format(value=raw))
                invalid.add(slot)  # type: ignore[arg-type]
    return " ".join(parts), invalid


def _response(
    prompt: str,
    intent: IntentType,
    entities: ExtractedEntities,
    reply: str,
    confidence: float = 1.0,
    source: str = "fallback",
    missing: list[SlotName] | None = None,
    client_record: ClientResolutionResponse | None = None,
    order_record: OrderRecord | None = None,
    role: Role = "customer",
    auth_token: str | None = None,
    needs_clarification: bool | None = None,
) -> CommandResponse:
    missing = missing or []
    return CommandResponse(
        received_prompt=prompt,
        intent=intent,
        confidence=confidence,
        entities=entities,
        source=source,  # type: ignore[arg-type]
        reply=reply,
        needs_clarification=bool(missing) if needs_clarification is None else needs_clarification,
        missing_fields=missing,
        order_ready=intent == "order" and not missing,
        client_record=client_record,
        order_record=order_record,
        role=role,
        auth_token=auth_token,
    )


def _remember_client(
    state: ConversationState,
    entities: ExtractedEntities,
    prompt: str,
    allow_bare_name: bool = False,
    expect_name: bool = False,
) -> bool:
    """Update the remembered client from this message and fill it into ``entities``.

    ``allow_bare_name`` accepts a message that is only a name (e.g. "Ion Popescu"),
    which is safe only when the message is not expected to be a product name.
    ``expect_name`` is set when the client was just asked for; lowercase names and
    lead-ins such as "Sunt ..." are then accepted too.
    Returns True if the message itself named a client.
    """
    named = entities.client or extract_client_name(prompt)
    if named is None and expect_name:
        named = extract_client_answer(prompt)
    if named is None and allow_bare_name:
        named = extract_bare_name(prompt)
    if named:
        state.client = named
    if entities.client is None:
        entities.client = state.client
    return named is not None


def _place_order(
    prompt: str, parsed: ParsedMessage, locale: str, db: Session, state: ConversationState
) -> CommandResponse:
    """Validate stock, create/reuse client, persist the order, and return confirmation.

    When the stock is insufficient, the available quantity and similar products are
    offered instead and the offer is remembered in ``state`` (US-13).
    """
    replies = get_messages(locale)
    entities = parsed.entities
    assert entities.product is not None
    assert entities.quantity is not None
    assert entities.client is not None

    phone = entities.phone or extract_phone(prompt)[0]
    email = entities.email or extract_email(prompt)[0]

    try:
        result = place_order(
            db,
            product_name=entities.product,
            quantity=entities.quantity,
            client_name=entities.client,
            phone=phone,
            email=email,
        )
    except ProductNotFoundError as exc:
        return _response(
            prompt,
            parsed.intent,
            entities,
            replies["order_product_not_found"].format(product=exc.product_name),
            confidence=parsed.confidence,
            source=parsed.source,
        )
    except InsufficientStockError as exc:
        state.stock_offer, reply = build_stock_offer(
            db, exc, entities.client, phone, email, locale
        )
        return _response(
            prompt,
            parsed.intent,
            entities,
            reply,
            confidence=parsed.confidence,
            source=parsed.source,
        )
    except ClientIdentityConflictError:
        return _response(
            prompt,
            parsed.intent,
            entities,
            replies["client_conflict"].format(client=entities.client),
            confidence=parsed.confidence,
            source=parsed.source,
        )
    except OrderProcessingError:
        return _response(
            prompt,
            parsed.intent,
            entities,
            replies["order_processing_failed"],
            confidence=parsed.confidence,
            source=parsed.source,
        )

    order = result.order
    stored_client = result.client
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
    reply = replies["order_confirmed"].format(
        order_id=order.id,
        client=stored_client.name,
        quantity=order.quantity,
        product=order.product_name,
        total=f"{order.total_price:.2f}",
        status=order.status,
    )
    return _response(
        prompt,
        parsed.intent,
        entities,
        reply,
        confidence=parsed.confidence,
        source=parsed.source,
        client_record=client_record,
        order_record=order_record,
    )


def _complete(
    prompt: str, parsed: ParsedMessage, locale: str, db: Session, state: ConversationState
) -> CommandResponse:
    """Respond to a fully specified request, placing orders or querying inventory."""
    if parsed.intent == "order":
        return _place_order(prompt, parsed, locale, db, state)

    if parsed.intent == "list_products":
        reply = list_products_reply(db, locale)
    elif parsed.intent == "stock_query" and parsed.entities.product:
        reply = stock_query_reply(db, parsed.entities.product, locale)
    else:
        reply = format_reply(parsed, locale=locale)

    return _response(
        prompt,
        parsed.intent,
        parsed.entities,
        reply,
        confidence=parsed.confidence,
        source=parsed.source,
    )


def _ask(prompt: str, pending: PendingRequest, locale: str) -> CommandResponse:
    missing = missing_slots(pending.intent, pending.entities)
    question = format_clarification(pending.intent, missing, pending.entities, locale)
    if pending.intent == "add_client":
        invalid_reply, invalid = _invalid_contact_reply(prompt, missing, locale)
        if invalid_reply:
            others = [slot for slot in missing if slot not in invalid]
            question = invalid_reply
            if others:
                question += " " + format_clarification(pending.intent, others, pending.entities, locale)
    return _response(
        prompt,
        pending.intent,
        pending.entities,
        question,
        confidence=pending.confidence,
        source=pending.source,
        missing=missing,
    )


def _create_client(
    prompt: str, state: ConversationState, request: ParsedMessage, locale: str, db: Session
) -> CommandResponse:
    """Store the new client once name, phone number and email are all known."""
    replies = get_messages(locale)
    state.pending = None
    entities = request.entities
    try:
        result = resolve_or_create_client(
            db, entities.client, entities.phone, entities.email, require_name_match=True
        )
    except ClientIdentityConflictError:
        return _response(
            prompt,
            "add_client",
            entities,
            replies["client_conflict"].format(client=entities.client),
            request.confidence,
            request.source,
        )
    assert result is not None  # a name is always present here, so a client is found or created
    stored, created = result
    state.client = stored.name
    record = ClientResolutionResponse(**ClientRecord.model_validate(stored).model_dump(), created=created)
    reply = replies["client_created" if created else "client_already_exists"].format(
        client=stored.name, phone=stored.phone or "-", email=stored.email or "-"
    )
    return _response(
        prompt,
        "add_client",
        entities,
        reply,
        request.confidence,
        request.source,
        client_record=record,
    )


def _start(
    prompt: str,
    state: ConversationState,
    parsed: ParsedMessage,
    locale: str,
    db: Session,
    role: Role = "customer",
) -> CommandResponse:
    """Handle a message that is not continuing a clarification."""
    state.pending = None
    if parsed.intent == "add_client":
        if role not in ("operator", "manager"):
            return _response(
                prompt,
                "add_client",
                parsed.entities,
                get_messages(locale)["role_forbidden"],
                parsed.confidence,
                parsed.source,
                role=role,
            )
        # The new client's name is never taken from the remembered client.
        return _advance_add_client(prompt, state, parsed, locale, db)

    named_client = _remember_client(
        state, parsed.entities, prompt, allow_bare_name=parsed.intent == "unknown"
    )

    if parsed.intent not in REQUIRED_SLOTS:
        if named_client:
            # The user only introduced themselves; remember them for later requests.
            reply = get_messages(locale)["client_noted"].format(client=state.client)
            return _response(
                prompt, parsed.intent, parsed.entities, reply, parsed.confidence, parsed.source
            )
        return _complete(prompt, parsed, locale, db, state)

    if not missing_slots(parsed.intent, parsed.entities):
        return _complete(prompt, parsed, locale, db, state)

    state.pending = PendingRequest(
        intent=parsed.intent,  # type: ignore[arg-type]
        entities=parsed.entities.model_copy(),
        confidence=parsed.confidence,
        source=parsed.source,
    )
    return _ask(prompt, state.pending, locale)


def _merge(base: ExtractedEntities, update: ExtractedEntities) -> ExtractedEntities:
    """Overlay the non-empty fields of ``update`` onto ``base``."""
    return base.model_copy(update=update.model_dump(exclude_none=True))


def _drop_pending(prompt: str, state: ConversationState, reply_key: str, locale: str) -> CommandResponse:
    """Abandon the pending request but keep the remembered client."""
    state.pending = None
    return _response(
        prompt,
        "unknown",
        ExtractedEntities(client=state.client),
        get_messages(locale)[reply_key],
    )


def _advance_add_client(
    prompt: str, state: ConversationState, request: ParsedMessage, locale: str, db: Session
) -> CommandResponse:
    """Create the client if all details are known, otherwise ask for the rest."""
    if not missing_slots("add_client", request.entities):
        return _create_client(prompt, state, request, locale, db)
    state.pending = PendingRequest(
        intent="add_client",
        entities=request.entities.model_copy(),
        confidence=request.confidence,
        source=request.source,
    )
    return _ask(prompt, state.pending, locale)


def _continue_add_client(
    prompt: str, state: ConversationState, parsed: ParsedMessage, locale: str, db: Session
) -> CommandResponse:
    """Merge a follow-up answer (name, phone number and/or email) into a pending new client."""
    pending = state.pending
    assert pending is not None
    missing_at_start = missing_slots(pending.intent, pending.entities)

    if parsed.intent == "add_client":
        # The request restated with (some) details: newer values win.
        answer = parsed.entities
    else:
        answer = ExtractedEntities(
            client=extract_client_answer(prompt) if "client" in missing_at_start else None,
            phone=extract_phone(prompt)[0],
            email=extract_email(prompt)[0],
        )
    pending.entities = _merge(pending.entities, answer)

    missing = missing_slots(pending.intent, pending.entities)
    if not missing:
        completed = ParsedMessage(
            intent="add_client",
            confidence=pending.confidence,
            entities=pending.entities,
            source=pending.source,
        )
        return _create_client(prompt, state, completed, locale, db)

    if len(missing) < len(missing_at_start):
        pending.attempts = 0  # the user made progress
    else:
        # Nothing new (or only invalid values) was supplied.
        pending.attempts += 1
        if pending.attempts >= MAX_CLARIFICATION_ATTEMPTS:
            return _drop_pending(prompt, state, "clarification_abandoned", locale)

    return _ask(prompt, pending, locale)


def _parse(prompt: str, catalog_products: list[str]) -> ParsedMessage:
    """Invoke parse_message with catalog context while staying compatible with 1-arg stubs."""
    try:
        return parse_message(prompt, catalog_products=catalog_products)
    except TypeError:
        return parse_message(prompt)


def _continue(
    prompt: str,
    state: ConversationState,
    locale: str,
    db: Session,
    catalog_products: list[str],
    role: Role = "customer",
) -> CommandResponse:
    """Handle a follow-up message while a clarification is pending."""
    pending = state.pending
    assert pending is not None

    if is_cancel_request(prompt):
        return _drop_pending(prompt, state, "clarification_cancelled", locale)

    missing_at_start = missing_slots(pending.intent, pending.entities)
    # The client asked for after a stock offer is read locally: the LLM parser may take
    # "pentru Ion Popescu" for a request to add a client.
    parsed = (
        fallback_parse_message(prompt)
        if pending.server_led
        else _parse(prompt, catalog_products)
    )

    if pending.intent == "add_client":
        if parsed.intent in ("order", "stock_query"):
            # The user moved on to another request: it replaces the pending client.
            return _start(prompt, state, parsed, locale, db, role)
        return _continue_add_client(prompt, state, parsed, locale, db)

    if pending.choices and parsed.intent in ("list_products", "stock_query") and (
        not parsed.entities.product or find_product_by_name(db, parsed.entities.product) is None
    ):
        # "What laptops do you have?" after "I want 5 laptops": repeat the products with
        # enough stock instead of the whole catalog.
        return _response(
            prompt,
            "list_products",
            pending.entities,
            _product_choices_reply(db, pending, locale),
            missing=missing_at_start,
        )

    if parsed.intent == "list_products":
        # Answer with the product catalog while preserving the pending clarification.
        return _response(
            prompt,
            "list_products",
            pending.entities,
            list_products_reply(db, locale),
            confidence=parsed.confidence,
            source=parsed.source,
            missing=missing_at_start,
        )

    if parsed.intent == "add_client":
        # An explicit "add client" request always replaces a pending order/stock query.
        return _start(prompt, state, parsed, locale, db, role)

    if parsed.intent in REQUIRED_SLOTS:
        with_known_client = parsed.entities.model_copy(
            update={"client": parsed.entities.client or state.client}
        )
        is_complete = not missing_slots(parsed.intent, with_known_client)
        switched_intent = parsed.intent != pending.intent and extract_slot_answer(
            strip_contact_details(prompt), missing_at_start
        ) == (None, None)
        if is_complete or switched_intent:
            # The user started a new request: it replaces the pending one.
            return _start(prompt, state, parsed, locale, db, role)
        if parsed.intent == pending.intent:
            # Same intent restated with partial details: newer values win.
            pending.entities = _merge(pending.entities, parsed.entities)

    still_missing = missing_slots(pending.intent, pending.entities)
    # Phone digits must never be read as a quantity.
    quantity, product = extract_slot_answer(strip_contact_details(prompt), still_missing)
    if pending.choices and "product" in still_missing:
        # Only one of the suggested products can be chosen; filler words are ignored.
        product = match_choice(strip_contact_details(prompt), pending.choices)
    pending.entities = _merge(
        pending.entities, ExtractedEntities(product=product, quantity=quantity)
    )
    pending.entities.client = None
    # Lenient name parsing only when the client was the one thing we asked for.
    only_client_missing = missing_at_start == ["client"]
    named_client = _remember_client(
        state,
        pending.entities,
        prompt,
        allow_bare_name="product" not in still_missing,
        expect_name=only_client_missing and parsed.intent not in REQUIRED_SLOTS,
    )

    if pending.choices and product:
        # A product picked from the suggestions of a generic order ("5 laptops").
        chosen = find_product_by_name(db, product)
        if chosen is not None:
            pending.entities.product = chosen.name
            wanted = pending.entities.quantity or 1
            if chosen.stock_quantity < wanted:
                # It cannot fill the order: offer what is available before asking more.
                state.pending = None
                error = InsufficientStockError(
                    product_name=chosen.name, available=chosen.stock_quantity, requested=wanted
                )
                state.stock_offer, reply = build_stock_offer(
                    db,
                    error,
                    pending.entities.client,
                    pending.entities.phone,
                    pending.entities.email,
                    locale,
                )
                return _response(prompt, "order", pending.entities, reply)

    missing = missing_slots(pending.intent, pending.entities)
    if not missing:
        state.pending = None
        completed = ParsedMessage(
            intent=pending.intent,
            confidence=pending.confidence,
            entities=pending.entities,
            source=pending.source,
        )
        return _complete(prompt, completed, locale, db, state)

    if len(missing) < len(missing_at_start) or named_client:
        pending.attempts = 0  # the user made progress
    else:
        pending.attempts += 1
        if pending.attempts >= MAX_CLARIFICATION_ATTEMPTS:
            return _drop_pending(prompt, state, "clarification_abandoned", locale)

    if pending.choices and "product" in missing:
        # The answer named none (or several) of the suggestions: list them again.
        return _response(
            prompt,
            "order",
            pending.entities,
            _product_choices_reply(db, pending, locale),
            missing=missing,
        )
    return _ask(prompt, pending, locale)


MAX_AUTH_ATTEMPTS = 3

_LOGOUT_PATTERN = re.compile(
    r"^(?:logout|log\s+out|sign\s+out|iesire|delogare|switch(?:\s+back)?\s+to\s+customer|revino\s+la\s+(?:client|customer))\b[!.?\s]*$",
    re.IGNORECASE,
)
_AUTH_ROLE_PATTERN = re.compile(
    r"^(?:i(?:'m|\s+am)|switch(?:\s+to)?|login(?:\s+as)?|sunt|autentificare(?:\s+ca)?|treci\s+la)\s+(?:a\s+|ca\s+)?([a-z]+)\b",
    re.IGNORECASE,
)
_TOTP_CODE_PATTERN = re.compile(r"(?<!\d)(\d{3}[\s\-]?\d{3})(?!\d)")


def _resolve_staff_role(token: str) -> StaffRole | None:
    lowered = token.lower()
    if lowered in ("operator", "manager"):
        return lowered  # type: ignore[return-value]
    matches = difflib.get_close_matches(lowered, ("operator", "manager"), n=1, cutoff=0.75)
    return matches[0] if matches else None  # type: ignore[return-value]


def _clear_pending_auth(state: ConversationState) -> None:
    state.pending_auth_role = None
    state.pending_auth_attempts = 0


def _handle_conversational_auth(
    prompt: str, state: ConversationState, current_role: Role, locale: str
) -> CommandResponse | None:
    """Handle role elevation via TOTP and logout locally before any external LLM call."""
    cleaned = strip_diacritics(prompt).strip()
    if not cleaned:
        return None
    replies = get_messages(locale)

    if _LOGOUT_PATTERN.match(cleaned):
        _clear_pending_auth(state)
        state.pending = None
        state.client = None
        state.messages.clear()
        return _response(
            prompt,
            "auth",
            ExtractedEntities(),
            replies["auth_logged_out"],
            confidence=1.0,
            source="fallback",
            role="customer",
            auth_token="",
        )

    role_match = _AUTH_ROLE_PATTERN.match(cleaned)
    matched_staff_role = _resolve_staff_role(role_match.group(1)) if role_match else None
    if state.pending_auth_role is not None and matched_staff_role is None:
        if is_cancel_request(prompt):
            _clear_pending_auth(state)
            return _response(
                prompt,
                "auth",
                ExtractedEntities(),
                replies["clarification_cancelled"],
                confidence=1.0,
                source="fallback",
                role=current_role,
            )

        code_match = _TOTP_CODE_PATTERN.search(cleaned)
        if code_match and verify_totp(state.pending_auth_role, code_match.group(1)):
            target_role = state.pending_auth_role
            _clear_pending_auth(state)
            token = issue_role_token(target_role)
            return _response(
                prompt,
                "auth",
                ExtractedEntities(),
                replies["auth_elevated"].format(role=target_role),
                confidence=1.0,
                source="fallback",
                role=target_role,
                auth_token=token,
            )

        state.pending_auth_attempts += 1
        if state.pending_auth_attempts >= MAX_AUTH_ATTEMPTS:
            _clear_pending_auth(state)
            return _response(
                prompt,
                "auth",
                ExtractedEntities(),
                replies["auth_abandoned"].format(role=current_role),
                confidence=1.0,
                source="fallback",
                role=current_role,
            )
        return _response(
            prompt,
            "auth",
            ExtractedEntities(),
            replies["auth_invalid_totp"],
            confidence=1.0,
            source="fallback",
            role=current_role,
            needs_clarification=True,
        )

    if matched_staff_role is not None:
        target_role = matched_staff_role
        code_match = _TOTP_CODE_PATTERN.search(cleaned)
        if code_match:
            if verify_totp(target_role, code_match.group(1)):
                _clear_pending_auth(state)
                token = issue_role_token(target_role)
                return _response(
                    prompt,
                    "auth",
                    ExtractedEntities(),
                    replies["auth_elevated"].format(role=target_role),
                    confidence=1.0,
                    source="fallback",
                    role=target_role,
                    auth_token=token,
                )
            state.pending_auth_role = target_role
            state.pending_auth_attempts = 1
            return _response(
                prompt,
                "auth",
                ExtractedEntities(),
                replies["auth_invalid_totp"],
                confidence=1.0,
                source="fallback",
                role=current_role,
                needs_clarification=True,
            )

        state.pending_auth_role = target_role
        state.pending_auth_attempts = 0
        return _response(
            prompt,
            "auth",
            ExtractedEntities(),
            replies["auth_ask_totp"].format(role=target_role),
            confidence=1.0,
            source="fallback",
            role=current_role,
            needs_clarification=True,
        )

    return None


def _accept_stock_offer(
    prompt: str, state: ConversationState, locale: str, db: Session
) -> CommandResponse | None:
    """Place the order the user chose from a pending stock offer (US-13).

    The offer is dropped whatever the answer; None means the message did not accept
    it and is handled as a new message.
    """
    offer = state.stock_offer
    state.stock_offer = None
    if offer is None:
        return None
    choice = choose_from_offer(prompt, offer)
    if choice is None:
        return None
    if offer.client is None:
        # The order named no client: ask for it before placing the chosen order.
        state.pending = PendingRequest(
            intent="order",
            entities=ExtractedEntities(
                product=choice.product,
                quantity=choice.quantity,
                phone=offer.phone,
                email=offer.email,
            ),
            server_led=True,
        )
        response = _ask(prompt, state.pending, locale)
        _remember_exchange(state, prompt, response.reply)
        return response
    order = ParsedMessage(
        intent="order",
        entities=ExtractedEntities(
            product=choice.product,
            quantity=choice.quantity,
            client=offer.client,
            phone=offer.phone,
            email=offer.email,
        ),
    )
    response = _place_order(prompt, order, locale, db, state)
    _remember_exchange(state, prompt, response.reply)
    return response


def _remember_exchange(state: ConversationState, prompt: str, reply: str) -> None:
    """Keep the agent's history in step with a turn answered outside it."""
    vault = ContactVault(state.contact_vault)
    state.messages.append({"role": "user", "content": vault.mask(prompt)})
    state.messages.append({"role": "assistant", "content": vault.mask(reply)})
    state.messages = state.messages[-MAX_HISTORY_MESSAGES:]


def _short_stock_order(
    prompt: str, state: ConversationState, locale: str, db: Session
) -> CommandResponse | None:
    """Answer an order for more than is in stock with the server's offer (US-13), else None.

    The message is parsed locally, before the LLM agent: the agent tends to check the
    stock and write its own answer, without the alternatives and without an offer that
    the next message can accept (or, without a client, it invents one). Orders that fit
    the stock, or that miss the product or quantity, are left to the usual flow. Without
    a client, accepting the offer asks for one.
    """
    if state.pending is not None:
        return None
    parsed = fallback_parse_message(prompt)
    if parsed.intent != "order" or not parsed.entities.product or not parsed.entities.quantity:
        return None
    product = find_product_by_name(db, parsed.entities.product)
    quantity = parsed.entities.quantity
    if product is None or product.stock_quantity >= quantity:
        return None
    phone = parsed.entities.phone or extract_phone(prompt)[0]
    email = parsed.entities.email or extract_email(prompt)[0]
    entities = parsed.entities.model_copy(
        update={
            "product": product.name,
            "client": parsed.entities.client or state.client,
            "phone": phone,
            "email": email,
        }
    )
    error = InsufficientStockError(
        product_name=product.name, available=product.stock_quantity, requested=quantity
    )
    state.stock_offer, reply = build_stock_offer(
        db, error, entities.client, phone, email, locale
    )
    _remember_exchange(state, prompt, reply)
    return _response(prompt, "order", entities, reply, confidence=parsed.confidence)


def _product_choices_reply(db: Session, pending: PendingRequest, locale: str) -> str:
    """List the products of a generic order ("5 laptops") against the current stock."""
    replies = get_messages(locale)
    quantity = pending.entities.quantity or 1
    query = pending.product_query or ""
    matches = [p for p in find_matching_products(db, query) if p.stock_quantity > 0]
    enough = [p for p in matches if p.stock_quantity >= quantity]
    if enough:
        return replies["product_choices"].format(
            product=query, quantity=quantity, items=catalog_items(enough, locale)
        )
    if matches:
        return replies["product_choices_short"].format(
            product=query, quantity=quantity, items=catalog_items(matches, locale)
        )
    return replies["product_choices_none"].format(product=query)


def _generic_order(
    prompt: str, state: ConversationState, locale: str, db: Session
) -> CommandResponse | None:
    """Suggest products for an order that names a kind of product, not one product.

    For "I want 5 laptops", only the laptops with at least 5 units in stock are
    suggested (or, if none has enough, the laptops in stock). The quantity and client
    are remembered, and the answer is handled by the deterministic flow, not the agent.
    """
    if state.pending is not None:
        return None
    parsed = fallback_parse_message(prompt)
    query = parsed.entities.product
    quantity = parsed.entities.quantity
    if parsed.intent != "order" or not query or not quantity:
        return None
    if find_product_by_name(db, query) is not None:
        return None
    matches = find_matching_products(db, query)
    if len(matches) < 2:
        return None
    phone = parsed.entities.phone or extract_phone(prompt)[0]
    email = parsed.entities.email or extract_email(prompt)[0]
    if parsed.entities.client:
        state.client = parsed.entities.client
    entities = ExtractedEntities(
        quantity=quantity,
        client=parsed.entities.client or state.client,
        phone=phone,
        email=email,
    )
    pending = PendingRequest(
        intent="order",
        entities=entities,
        confidence=parsed.confidence,
        server_led=True,
        product_query=query,
    )
    reply = _product_choices_reply(db, pending, locale)
    in_stock = [p for p in matches if p.stock_quantity > 0]
    enough = [p for p in in_stock if p.stock_quantity >= quantity]
    if in_stock:
        # Remember exactly the products the reply lists, so a short answer picks among them.
        pending.choices = tuple(p.name for p in (enough or in_stock))
        state.pending = pending
    _remember_exchange(state, prompt, reply)
    return _response(
        prompt,
        "order",
        entities,
        reply,
        confidence=parsed.confidence,
        missing=missing_slots("order", entities) if in_stock else None,
    )


def _order_history(
    prompt: str, state: ConversationState, locale: str, db: Session, role: Role
) -> CommandResponse | None:
    """Answer a staff question about a client's past orders (US-15), else None."""
    client = extract_order_history_client(prompt)
    if client is None:
        return None
    state.pending = None
    entities = ExtractedEntities(client=client)
    if role not in STAFF_ROLES:
        reply = get_messages(locale)["role_forbidden"]
    else:
        reply = order_history_reply(db, client, locale)
    return _response(prompt, "order_history", entities, reply, role=role)


def _with_recommendations(
    response: CommandResponse, db: Session, role: Role, locale: str
) -> CommandResponse:
    """Append product recommendations to a successful order confirmation (US-15)."""
    order = response.order_record
    if order is not None:
        response.reply = with_recommendations(
            response.reply, db, order.client_id, order.product_id, role, locale
        )
    return response


def _blocked_response(
    prompt: str, verdict: SafetyVerdict, locale: str, role: Role
) -> CommandResponse:
    """Polite reply to a message refused by the safety filter (US-21)."""
    replies = get_messages(locale)
    parts = [replies[f"safety_{verdict.category}"]] if verdict.category else []
    if verdict.paused:
        parts.append(replies["safety_paused"].format(minutes=verdict.minutes_left))
    response = _response(prompt, "blocked", ExtractedEntities(), " ".join(parts), role=role)
    response.safety_category = verdict.category
    return response


def handle_turn(
    prompt: str,
    locale: str | None,
    conversation_id: str | None,
    store: ConversationStore,
    db: Session,
    role: Role = "customer",
) -> CommandResponse:
    """Process one chat message using and updating the conversation's stored context."""
    state = store.get(conversation_id) or ConversationState()
    conversation_id = conversation_id or store.new_id()

    if locale is not None:
        resolved_locale = normalize_locale(locale)
    else:
        resolved_locale = detect_locale(prompt, fallback=state.locale or DEFAULT_LOCALE)
    state.locale = resolved_locale

    # The safety filter runs before the parser, the agent and every tool. Blocked
    # messages are not added to the history and change nothing in the database.
    verdict = check_message(prompt, state, store.now())
    if verdict is not None:
        blocked = _blocked_response(prompt, verdict, resolved_locale, role)
        store.save(conversation_id, state)
        blocked.conversation_id = conversation_id
        return blocked

    auth_response = _handle_conversational_auth(prompt, state, role, resolved_locale)
    if auth_response is not None:
        state.stock_offer = None
        store.save(conversation_id, state)
        auth_response.conversation_id = conversation_id
        return auth_response

    def finish(response: CommandResponse) -> CommandResponse:
        response.role = role
        store.save(conversation_id, state)
        response.conversation_id = conversation_id
        return redact_for_role(_with_recommendations(response, db, role, resolved_locale), role)

    offer_response = _accept_stock_offer(prompt, state, resolved_locale, db)
    if offer_response is not None:
        return finish(offer_response)

    history_response = _order_history(prompt, state, resolved_locale, db, role)
    if history_response is not None:
        return finish(history_response)

    short_stock_response = _short_stock_order(prompt, state, resolved_locale, db)
    if short_stock_response is not None:
        return finish(short_stock_response)

    generic_order_response = _generic_order(prompt, state, resolved_locale, db)
    if generic_order_response is not None:
        return finish(generic_order_response)

    catalog_products = list_product_names(db)
    if state.pending is not None and state.pending.server_led:
        response = _continue(prompt, state, resolved_locale, db, catalog_products, role=role)
        _remember_exchange(state, prompt, response.reply)
        return finish(response)

    agent_response = run_agent_turn(prompt, state, db, role=role, locale=resolved_locale)
    if agent_response is not None:
        return finish(agent_response)

    if state.pending is not None:
        response = _continue(
            prompt, state, resolved_locale, db, catalog_products, role=role
        )
    else:
        response = _start(
            prompt,
            state,
            _parse(prompt, catalog_products),
            resolved_locale,
            db,
            role=role,
        )

    return finish(response)

"""OpenRouter free chat LLM client for flexible entity extraction and natural replies."""

import json
import logging
import os
import re
from typing import Any

import httpx

from app.nlp.contact import mask_contact_details
from app.nlp.lang import ALL_AMBIGUOUS_PRODUCT_WORDS
from app.nlp.normalizer import normalize_text, parse_quantity_text
from app.schemas import ExtractedEntities, IntentType, ParsedMessage

logger = logging.getLogger(__name__)

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_CHAT_MODEL = "nvidia/nemotron-3.5-lightning:free"
LLM_TIMEOUT_SECONDS = 4.5

VALID_INTENTS: set[str] = {
    "order",
    "stock_query",
    "list_products",
    "add_client",
    "greeting",
    "unknown",
}

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _get_chat_config() -> tuple[str, str]:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    model = (
        os.getenv("OPENROUTER_CHAT_MODEL", DEFAULT_CHAT_MODEL).strip()
        or DEFAULT_CHAT_MODEL
    )
    return api_key, model


def llm_extract_message(
    prompt: str, catalog_products: list[str]
) -> ParsedMessage | None:
    """Use a free OpenRouter chat model to classify intent and extract entities flexibly.

    Returns None when OPENROUTER_API_KEY is unset or when the upstream call fails,
    allowing callers to fall back to the Decider model and deterministic parser.
    """
    api_key, model = _get_chat_config()
    if not api_key:
        return None

    catalog_json = json.dumps(catalog_products, ensure_ascii=False)
    system_prompt = (
        "You are an NLP extractor for a bilingual (Romanian/English) CRM chatbot.\n"
        f"Available product catalog: {catalog_json}.\n"
        "Analyze the customer's message (may contain typos, slang, or missing diacritics) and return ONLY valid JSON:\n"
        '{"intent": "order"|"stock_query"|"list_products"|"add_client"|"greeting"|"unknown", '
        '"product": string|null, "quantity": integer|null, "client": string|null}.\n'
        "Rules:\n"
        "- Use 'list_products' whenever the user asks what products are available, asks to see the catalog, "
        "or says they do not know what products you sell (e.g. 'ce produse ai?', 'ce produse pot sa comand?', 'what products do you have?').\n"
        "- Use 'stock_query' ONLY when asking about the stock of a specific product.\n"
        "- Match 'product' to the closest catalog product name when clearly referring to one; "
        "if the requested product is not in the catalog, return the product name mentioned by the user; "
        "if vague (e.g. 'ceva', 'something'), return null.\n"
        "- Convert number words (e.g. 'doua', 'three', 'un') to positive integers for 'quantity'.\n"
        "- Extract the customer's full name for 'client' if mentioned, else null.\n"
        "- Return ONLY the JSON object, with no extra text."
    )
    safe_prompt = mask_contact_details(prompt)
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0,
        "max_tokens": 140,
        "reasoning": {"effort": "none"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": safe_prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        with httpx.Client(timeout=LLM_TIMEOUT_SECONDS) as client:
            response = client.post(OPENROUTER_CHAT_URL, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        content = data["choices"][0]["message"]["content"]
        parsed_json = json.loads(_strip_json_fences(content))
        if not isinstance(parsed_json, dict):
            return None
    except Exception as exc:
        logger.warning("OpenRouter LLM extraction failed (%s); falling back.", exc)
        return None

    raw_intent = parsed_json.get("intent", "unknown")
    intent: IntentType = raw_intent if raw_intent in VALID_INTENTS else "unknown"  # type: ignore[assignment]

    raw_product = parsed_json.get("product")
    product = raw_product.strip() if isinstance(raw_product, str) and raw_product.strip() else None
    if product and normalize_text(product) in ALL_AMBIGUOUS_PRODUCT_WORDS:
        product = None

    raw_qty = parsed_json.get("quantity")
    quantity: int | None = None
    if isinstance(raw_qty, int) and not isinstance(raw_qty, bool) and raw_qty > 0:
        quantity = raw_qty
    elif isinstance(raw_qty, str):
        quantity = parse_quantity_text(raw_qty)

    raw_client = parsed_json.get("client")
    client_name = (
        raw_client.strip() if isinstance(raw_client, str) and raw_client.strip() else None
    )

    return ParsedMessage(
        intent=intent,
        confidence=0.95,
        entities=ExtractedEntities(product=product, quantity=quantity, client=client_name),
        source="openrouter",
    )


def llm_polish_reply(
    user_prompt: str,
    base_reply: str,
    locale: str,
    required_tokens: tuple[str, ...] = (),
) -> str | None:
    """Rephrase a deterministic backend reply into natural conversational text.

    Strictly verifies that every token in ``required_tokens`` (such as order IDs,
    totals, or stock counts) is preserved verbatim. Returns None on failure so
    the caller keeps ``base_reply``.
    """
    api_key, model = _get_chat_config()
    if not api_key:
        return None

    language = "English" if locale == "en" else "Romanian"
    required_note = (
        f" You MUST include these exact tokens verbatim: {', '.join(required_tokens)}."
        if required_tokens
        else ""
    )
    system_prompt = (
        f"You are a friendly, concise CRM sales assistant replying in {language}. "
        "Rewrite the factual backend response so it sounds natural and helpful (1-2 short sentences). "
        "Do NOT invent products, prices, quantities, or order numbers, and do NOT change any numbers or statuses."
        f"{required_note}"
    )
    safe_user_prompt = mask_contact_details(user_prompt)
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.3,
        "max_tokens": 160,
        "reasoning": {"effort": "none"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": f"Customer message: {safe_user_prompt}\nFactual response: {base_reply}",
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        with httpx.Client(timeout=LLM_TIMEOUT_SECONDS) as client:
            response = client.post(OPENROUTER_CHAT_URL, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        polished = data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        logger.warning("OpenRouter LLM reply polish failed (%s); keeping template reply.", exc)
        return None

    if not polished:
        return None
    if any(token not in polished for token in required_tokens):
        logger.warning("OpenRouter LLM reply omitted required facts; keeping template reply.")
        return None
    return polished

"""Actionable alternatives when an order asks for more than is in stock (US-13).

When an order fails for insufficient stock, the order is still refused and the stock
is unchanged, but the reply offers the quantity that is available and up to three
products of the same category with enough stock for the requested quantity, closest
in price. The offer is remembered in the conversation (in memory only), so the next
message can accept it:

* "da" / "yes" orders the available quantity; "ok, 5" orders 5 of them;
* naming one of the suggested products orders it instead;
* anything else drops the offer and the message is handled as usual.
"""

from dataclasses import dataclass
import re

from sqlalchemy.orm import Session

from app.inventory_service import find_product_by_name, find_similar_products
from app.locales import get_messages
from app.nlp.lang import ALL_NUMERALS, ALL_PACKS
from app.nlp.normalizer import normalize_text
from app.order_service import InsufficientStockError


@dataclass(frozen=True)
class StockOffer:
    """What was offered after an order failed for insufficient stock."""

    product: str
    requested: int
    available: int
    client: str | None
    phone: str | None = None
    email: str | None = None
    alternatives: tuple[str, ...] = ()


@dataclass(frozen=True)
class OfferChoice:
    """The order the user chose from an offer."""

    product: str
    quantity: int


def build_stock_offer(
    db: Session,
    error: InsufficientStockError,
    client: str | None,
    phone: str | None,
    email: str | None,
    locale: str,
) -> tuple[StockOffer | None, str]:
    """Return the offer to remember (None if there is nothing to offer) and the reply."""
    replies = get_messages(locale)
    product = find_product_by_name(db, error.product_name)
    # Only products that can fill the whole requested quantity are suggested.
    alternatives = (
        find_similar_products(db, product, min_quantity=error.requested) if product is not None else []
    )

    parts = [
        replies["order_insufficient_stock"].format(
            product=error.product_name, requested=error.requested, available=error.available
        )
    ]
    if error.available > 0:
        parts.append(
            replies["stock_offer_available"].format(
                available=error.available, product=error.product_name
            )
        )
    if alternatives:
        items = ", ".join(
            replies["catalog_item"].format(
                product=p.name, quantity=p.stock_quantity, price=f"{float(p.price or 0.0):.2f}"
            )
            for p in alternatives
        )
        parts.append(replies["stock_offer_alternatives"].format(items=items))
    if error.available <= 0 and not alternatives:
        return None, parts[0]

    parts.append(replies["stock_offer_other_cancels"])
    offer = StockOffer(
        product=error.product_name,
        requested=error.requested,
        available=error.available,
        client=client,
        phone=phone,
        email=email,
        alternatives=tuple(p.name for p in alternatives),
    )
    return offer, " ".join(parts)


_TOKEN = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")
_NUMBER = re.compile(r"\d+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(normalize_text(text))


def _quantity(tokens: list[str]) -> int | None:
    for token in tokens:
        if _NUMBER.fullmatch(token):
            value = int(token)
            return value if value > 0 else None
        if token in ALL_NUMERALS:
            return ALL_NUMERALS[token]
    return None


def _accepted_quantity(prompt: str, offer: StockOffer) -> int | None:
    """Return the quantity for a reply such as "da", "ok, 5" or "yes please, 3 units"."""
    if offer.available <= 0:
        return None
    text = re.sub(r"[^\w\s'-]", " ", normalize_text(prompt))
    text = re.sub(r"\s+", " ", text).strip()
    for pack in ALL_PACKS:
        if not pack.offer_accept_pattern.match(text):
            continue
        rest = pack.offer_accept_pattern.sub(" ", text, count=1)
        for other in ALL_PACKS:
            rest = other.offer_filler_pattern.sub(" ", rest)
            rest = other.unit_words_pattern.sub(" ", rest)
        tokens = rest.split()
        quantity = _quantity(tokens)
        if quantity is None:
            if tokens:
                return None
            return offer.available
        if len(tokens) > 1:
            return None
        # A quantity above the available stock is refused again with a new offer.
        return quantity
    return None


def _chosen_alternative(prompt: str, offer: StockOffer) -> OfferChoice | None:
    """Return the suggested product the user named, with the quantity they asked for.

    A product counts as named when the message contains a word of its name (with at
    least one letter) that no other suggested product has, e.g. "P2723" or "Latitude".
    """
    tokens = _tokens(prompt)
    names = {alt: set(_tokens(alt)) for alt in offer.alternatives}
    chosen: list[str] = []
    for alt, alt_tokens in names.items():
        others = set().union(*(t for a, t in names.items() if a != alt))
        distinctive = {t for t in alt_tokens - others if re.search(r"[a-z]", t)}
        if distinctive & set(tokens):
            chosen.append(alt)
    if len(chosen) != 1:
        return None
    product = chosen[0]
    # Words of the product name (such as the "27" in a 27" monitor) are not a quantity.
    product_tokens = names[product]
    quantity = _quantity([t for t in tokens if t not in product_tokens])
    return OfferChoice(product=product, quantity=quantity or offer.requested)


def choose_from_offer(prompt: str, offer: StockOffer) -> OfferChoice | None:
    """Return the order the user chose from ``offer``, or None if they did not accept it."""
    quantity = _accepted_quantity(prompt, offer)
    if quantity is not None:
        return OfferChoice(product=offer.product, quantity=quantity)
    return _chosen_alternative(prompt, offer)

import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import DEFAULT_PRODUCT_CATEGORY, Product
from app.identity import normalize_name
from app.locales import get_messages

DEMO_PRODUCTS_PATH = Path(__file__).parent / "data" / "demo_products.json"

# Stock at or below this level is considered critical in the dashboard (US-10);
# the value is exposed on every product record so the UI stays display-only.
CRITICAL_STOCK_THRESHOLD = 5


class DuplicateProductError(Exception):
    """Raised when a product with the same normalized name already exists."""


# Most alternatives suggested when a product does not have enough stock (US-13).
MAX_ALTERNATIVES = 3


def _canonical_category(db: Session, category: str) -> str:
    """Reuse the spelling of an existing category that differs only in case or diacritics."""
    wanted = normalize_name(category)
    for (existing,) in db.query(Product.category).distinct():
        if normalize_name(existing) == wanted:
            return existing
    return category


def create_product(
    db: Session,
    name: str,
    price: float,
    stock_quantity: int,
    category: str = DEFAULT_PRODUCT_CATEGORY,
) -> Product:
    """Store a new product with its initial stock (US-08) and category (US-13).

    Names are unique ignoring case, extra spaces and diacritics.
    """
    product = Product(
        name=name,
        price=price,
        stock_quantity=stock_quantity,
        category=_canonical_category(db, category),
    )
    if db.query(Product).filter(Product.normalized_name == product.normalized_name).first():
        raise DuplicateProductError(f"A product named '{product.name}' already exists")
    db.add(product)
    try:
        db.commit()
    except IntegrityError as exc:  # a concurrent insert of the same name
        db.rollback()
        raise DuplicateProductError(f"A product named '{product.name}' already exists") from exc
    db.refresh(product)
    return product


def list_products(db: Session) -> list[Product]:
    """Return all products ordered by name, for the stock list."""
    return db.query(Product).order_by(Product.normalized_name).all()


def load_demo_products(path: Path = DEMO_PRODUCTS_PATH) -> list[dict[str, Any]]:
    """Read the demo catalog: products with similar names that exercise disambiguation."""
    return json.loads(path.read_text(encoding="utf-8"))


def seed_products(db: Session, products: list[dict[str, Any]] | None = None) -> int:
    """Insert the catalog products that are missing; existing products are left untouched.

    Returns the number of products inserted, so running it again inserts nothing.
    """
    catalog = load_demo_products() if products is None else products
    existing = {name for (name,) in db.query(Product.normalized_name)}
    inserted = 0
    for item in catalog:
        product = Product(
            name=item["name"],
            price=item["price"],
            stock_quantity=item["stock_quantity"],
            category=item.get("category", DEFAULT_PRODUCT_CATEGORY),
        )
        if product.normalized_name in existing:
            continue
        db.add(product)
        existing.add(product.normalized_name)
        inserted += 1
    db.commit()
    return inserted


def _token_stem_matches(query_token: str, catalog_token: str) -> bool:
    """Match singular/plural or inflected forms sharing a stem of at least 4 chars."""
    if query_token == catalog_token:
        return True
    shorter, longer = (
        (query_token, catalog_token)
        if len(query_token) <= len(catalog_token)
        else (catalog_token, query_token)
    )
    if len(shorter) >= 4 and longer.startswith(shorter):
        return True
    # Handle Romanian plural vowel/consonant shifts like monitor -> monitoare, tastatura -> tastaturi.
    if len(shorter) >= 5 and len(longer) >= 5 and shorter[:5] == longer[:5]:
        return True
    return False


_WORD = re.compile(r"[a-z0-9]+")


def _tokens_contained(query_tokens: list[str], catalog_tokens: list[str]) -> bool:
    """True if every query word matches a different word of the catalog name, in any order."""
    remaining = list(catalog_tokens)
    for query_token in query_tokens:
        match = next((ct for ct in remaining if _token_stem_matches(query_token, ct)), None)
        if match is None:
            return False
        remaining.remove(match)
    return True


def find_product_by_name(db: Session, product_name: str) -> Product | None:
    """Look up a product by name.

    Tries, in order: the exact normalized name; a name with the same words (allowing
    plural or inflected forms); the only product whose name contains all the given
    words, so "Dell Latitude 5540" finds "Laptop Dell Latitude 5540". A partial name
    that fits several products (such as "Dell Latitude") finds nothing.
    """
    normalized = normalize_name(product_name)
    if not normalized:
        return None

    exact = db.query(Product).filter(Product.normalized_name == normalized).first()
    if exact is not None:
        return exact

    query_tokens = normalized.split()
    candidates = db.query(Product).all()
    matches: list[Product] = []
    for candidate in candidates:
        cand_tokens = candidate.normalized_name.split()
        if len(query_tokens) == len(cand_tokens) and all(
            _token_stem_matches(qt, ct) for qt, ct in zip(query_tokens, cand_tokens)
        ):
            matches.append(candidate)
    if matches:
        return matches[0] if len(matches) == 1 else None

    # Punctuation such as the inch mark in 27" is ignored when comparing words.
    words = _WORD.findall(normalized)
    partial = [c for c in candidates if _tokens_contained(words, _WORD.findall(c.normalized_name))]
    return partial[0] if len(partial) == 1 else None


def find_matching_products(db: Session, query: str) -> list[Product]:
    """Return the products whose name or category contains every word of ``query``.

    Used for generic requests such as "laptops" or "mouse-uri"; catalog order.
    """
    words = _WORD.findall(normalize_name(query))
    if not words:
        return []
    products = db.query(Product).order_by(Product.id.asc()).all()
    return [
        p
        for p in products
        if _tokens_contained(words, _WORD.findall(p.normalized_name))
        or _tokens_contained(words, _WORD.findall(normalize_name(p.category or "")))
    ]


def match_choice(text: str, choices: list[str] | tuple[str, ...]) -> str | None:
    """Return the one product in ``choices`` that ``text`` names, or None.

    Words that match no word of any choice ("I want the", "vreau pe cel", a client
    name) are ignored; every remaining word must match the chosen name. So "I want
    the e16 gen 1" picks "Laptop Lenovo ThinkPad E16 Gen 1", while "ThinkPad" alone
    is ambiguous when several ThinkPads were suggested.
    """
    choice_words = {choice: _WORD.findall(normalize_name(choice)) for choice in choices}
    all_words = [word for words in choice_words.values() for word in words]
    words = [
        word
        for word in _WORD.findall(normalize_name(text))
        if any(_token_stem_matches(word, candidate) for candidate in all_words)
    ]
    if not words:
        return None
    matches = [choice for choice, cw in choice_words.items() if _tokens_contained(words, cw)]
    return matches[0] if len(matches) == 1 else None


def catalog_items(products: list[Product], locale: str) -> str:
    """Format products as "name (N units, price RON)", comma separated."""
    replies = get_messages(locale)
    return ", ".join(
        replies["catalog_item"].format(
            product=p.name,
            quantity=p.stock_quantity,
            price=f"{float(p.price or 0.0):.2f}",
        )
        for p in products
    )


def find_similar_products(
    db: Session, product: Product, limit: int = MAX_ALTERNATIVES, min_quantity: int = 1
) -> list[Product]:
    """Return products of the same category with at least ``min_quantity`` in stock,
    closest in price first (US-13).

    Products in the default category are not considered similar to each other,
    since that category only means the product was never categorized.
    """
    if product.category == DEFAULT_PRODUCT_CATEGORY:
        return []
    candidates = (
        db.query(Product)
        .filter(
            Product.category == product.category,
            Product.id != product.id,
            Product.stock_quantity >= max(1, min_quantity),
        )
        .all()
    )
    price = float(product.price or 0.0)
    candidates.sort(key=lambda p: (abs(float(p.price or 0.0) - price), p.normalized_name))
    return candidates[:limit]


def list_product_names(db: Session) -> list[str]:
    """Return all product names currently in the catalog."""
    return [name for (name,) in db.query(Product.name).order_by(Product.id.asc()).all()]


def list_products_reply(db: Session, locale: str, min_quantity: int | None = None) -> str:
    """Return a localized summary of the catalog.

    With ``min_quantity``, only products with at least that many units in stock.
    """
    query = db.query(Product)
    if min_quantity is not None:
        query = query.filter(Product.stock_quantity >= min_quantity)
    products = query.order_by(Product.id.asc()).all()
    replies = get_messages(locale)
    if not products:
        if min_quantity is not None:
            return replies["catalog_empty_for_quantity"].format(quantity=min_quantity)
        return replies["catalog_empty"]
    return replies["catalog_list"].format(items=catalog_items(products, locale))


def stock_query_reply(db: Session, product_name: str, locale: str) -> str:
    """Return a localized, read-only stock result for a product name."""
    product = find_product_by_name(db, product_name)
    replies = get_messages(locale)

    if product is None:
        return replies["stock_query_not_found"].format(product=product_name)
    if product.stock_quantity == 0:
        return replies["stock_query_unavailable"].format(product=product.name)
    return replies["stock_query_available"].format(
        product=product.name, quantity=product.stock_quantity
    )

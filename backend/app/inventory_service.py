from sqlalchemy.orm import Session

from app.database import Product
from app.identity import normalize_name
from app.locales import get_messages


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


def find_product_by_name(db: Session, product_name: str) -> Product | None:
    """Look up a product by exact normalized name, falling back to a unique stem match."""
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

    return matches[0] if len(matches) == 1 else None


def list_product_names(db: Session) -> list[str]:
    """Return all product names currently in the catalog."""
    return [name for (name,) in db.query(Product.name).order_by(Product.id.asc()).all()]


def list_products_reply(db: Session, locale: str) -> str:
    """Return a localized summary of all products currently in the catalog."""
    products = db.query(Product).order_by(Product.id.asc()).all()
    replies = get_messages(locale)
    if not products:
        return replies["catalog_empty"]
    items = ", ".join(
        replies["catalog_item"].format(
            product=p.name,
            quantity=p.stock_quantity,
            price=f"{float(p.price or 0.0):.2f}",
        )
        for p in products
    )
    return replies["catalog_list"].format(items=items)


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

from sqlalchemy.orm import Session

from app.database import Product
from app.identity import normalize_name
from app.locales import get_messages


def stock_query_reply(db: Session, product_name: str, locale: str) -> str:
    """Return a localized, read-only stock result for a product name."""
    product = (
        db.query(Product)
        .filter(Product.normalized_name == normalize_name(product_name))
        .first()
    )
    replies = get_messages(locale)

    if product is None:
        return replies["stock_query_not_found"].format(product=product_name)
    if product.stock_quantity == 0:
        return replies["stock_query_unavailable"].format(product=product.name)
    return replies["stock_query_available"].format(
        product=product.name, quantity=product.stock_quantity
    )

import json
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Product
from app.identity import normalize_name
from app.locales import get_messages

DEMO_PRODUCTS_PATH = Path(__file__).parent / "data" / "demo_products.json"


class DuplicateProductError(Exception):
    """Raised when a product with the same normalized name already exists."""


def create_product(db: Session, name: str, price: float, stock_quantity: int) -> Product:
    """Store a new product with its initial stock (US-08).

    Names are unique ignoring case, extra spaces and diacritics.
    """
    product = Product(name=name, price=price, stock_quantity=stock_quantity)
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
            name=item["name"], price=item["price"], stock_quantity=item["stock_quantity"]
        )
        if product.normalized_name in existing:
            continue
        db.add(product)
        existing.add(product.normalized_name)
        inserted += 1
    db.commit()
    return inserted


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

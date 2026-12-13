"""End-to-end order placement service (US-11)."""

from dataclasses import dataclass

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.client_service import ClientIdentityConflictError
from app.database import Client, Order, Product
from app.identity import normalize_email, normalize_name, normalize_phone
from app.inventory_service import find_product_by_name

ORDER_STATUS_NEW = "Nouă"


class ProductNotFoundError(Exception):
    """Raised when the requested product does not exist in the catalog."""

    def __init__(self, product_name: str) -> None:
        super().__init__(f"Product not found: {product_name}")
        self.product_name = product_name


class InsufficientStockError(Exception):
    """Raised when available stock is smaller than the requested quantity."""

    def __init__(self, product_name: str, available: int, requested: int) -> None:
        super().__init__(
            f"Insufficient stock for {product_name}: requested {requested}, available {available}"
        )
        self.product_name = product_name
        self.available = available
        self.requested = requested


@dataclass(frozen=True)
class OrderPlacementResult:
    order: Order
    client: Client
    client_created: bool


def _resolve_or_create_order_client(
    db: Session,
    name: str,
    phone: str | None = None,
    email: str | None = None,
) -> tuple[Client, bool]:
    """Reuse an existing client or create a new one within the caller's transaction."""
    cleaned_name = name.strip()
    normalized_name = normalize_name(cleaned_name)
    normalized_phone = normalize_phone(phone)
    normalized_email = normalize_email(email)

    by_name = (
        db.query(Client).filter(Client.normalized_name == normalized_name).first()
        if normalized_name
        else None
    )
    by_phone = (
        db.query(Client).filter(Client.phone == normalized_phone).first()
        if normalized_phone
        else None
    )
    by_email = (
        db.query(Client).filter(Client.email == normalized_email).first()
        if normalized_email
        else None
    )

    matched_ids = {match.id for match in (by_name, by_phone, by_email) if match is not None}
    if len(matched_ids) > 1:
        raise ClientIdentityConflictError(
            "The supplied name, phone number and email belong to different clients"
        )

    existing = by_phone or by_email or by_name
    if existing is not None:
        if normalized_phone and existing.phone is None:
            existing.phone = normalized_phone
        if normalized_email and existing.email is None:
            existing.email = normalized_email
        db.flush()
        return existing, False

    client = Client(
        name=cleaned_name,
        normalized_name=normalized_name,
        phone=normalized_phone,
        email=normalized_email,
    )
    db.add(client)
    db.flush()
    return client, True


def place_order(
    db: Session,
    *,
    product_name: str,
    quantity: int,
    client_name: str,
    phone: str | None = None,
    email: str | None = None,
) -> OrderPlacementResult:
    """Validate stock, resolve/create client, decrement stock, and persist the order atomically."""
    if quantity <= 0:
        raise ValueError("Order quantity must be a positive integer")

    product = find_product_by_name(db, product_name)
    if product is None:
        raise ProductNotFoundError(product_name)

    if product.stock_quantity < quantity:
        raise InsufficientStockError(
            product_name=product.name,
            available=product.stock_quantity,
            requested=quantity,
        )

    try:
        updated = db.execute(
            update(Product)
            .where(Product.id == product.id, Product.stock_quantity >= quantity)
            .values(stock_quantity=Product.stock_quantity - quantity)
        )
        if updated.rowcount != 1:
            db.rollback()
            db.refresh(product)
            raise InsufficientStockError(
                product_name=product.name,
                available=product.stock_quantity,
                requested=quantity,
            )

        client, client_created = _resolve_or_create_order_client(
            db, client_name, phone=phone, email=email
        )

        unit_price = float(product.price or 0.0)
        total_price = round(unit_price * quantity, 2)
        order = Order(
            client_id=client.id,
            product_id=product.id,
            product_name=product.name,
            quantity=quantity,
            unit_price=unit_price,
            total_price=total_price,
            description=f"{quantity}x {product.name}",
            status=ORDER_STATUS_NEW,
        )
        db.add(order)
        db.commit()
        db.refresh(order)
        db.refresh(client)
        return OrderPlacementResult(
            order=order, client=client, client_created=client_created
        )
    except Exception:
        db.rollback()
        raise

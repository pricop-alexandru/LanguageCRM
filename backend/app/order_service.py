"""End-to-end order placement service (US-11) with atomic stock updates (US-12)."""

from dataclasses import dataclass
import time

from sqlalchemy import update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.client_service import ClientIdentityConflictError
from app.database import Client, Order, Product
from app.identity import normalize_email, normalize_name, normalize_phone
from app.inventory_service import find_product_by_name

ORDER_STATUS_NEW = "Nouă"

# SQLite allows one writer at a time. A concurrent order waits up to the driver's busy
# timeout; if it still finds the database locked, the whole transaction is retried.
LOCKED_RETRY_ATTEMPTS = 3
LOCKED_RETRY_BACKOFF_SECONDS = 0.1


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


class OrderProcessingError(Exception):
    """Raised when the order could not be written (e.g. the database stayed locked).

    The transaction was rolled back, so neither the stock nor the clients changed.
    """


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
    """Validate stock, resolve/create client, decrement stock, and persist the order atomically.

    The stock decrement, the client and the order are written in one transaction, so a
    failure leaves no partial changes (US-12). The decrement is a conditional
    ``UPDATE ... WHERE stock_quantity >= quantity``, so concurrent orders can never sell
    the same units: the database re-checks the stock while holding the write lock.

    Raises ``ProductNotFoundError``, ``InsufficientStockError``,
    ``ClientIdentityConflictError`` or ``OrderProcessingError``.
    """
    if quantity <= 0:
        raise ValueError("Order quantity must be a positive integer")

    for attempt in range(1, LOCKED_RETRY_ATTEMPTS + 1):
        try:
            return _place_order_once(
                db,
                product_name=product_name,
                quantity=quantity,
                client_name=client_name,
                phone=phone,
                email=email,
            )
        except OperationalError as exc:
            db.rollback()
            if not _is_database_locked(exc):
                raise
            if attempt == LOCKED_RETRY_ATTEMPTS:
                raise OrderProcessingError(
                    "The database is busy; the order was not placed"
                ) from exc
            time.sleep(LOCKED_RETRY_BACKOFF_SECONDS * attempt)
    raise AssertionError("unreachable")


def _is_database_locked(exc: OperationalError) -> bool:
    message = str(exc.orig).lower()
    return "database is locked" in message or "database is busy" in message


def _place_order_once(
    db: Session,
    *,
    product_name: str,
    quantity: int,
    client_name: str,
    phone: str | None,
    email: str | None,
) -> OrderPlacementResult:
    """Run one attempt of the order transaction; rolls back everything on any error."""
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

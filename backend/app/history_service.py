"""Client order history and product recommendations (US-15).

Staff (operator/manager) can ask for a client's orders in the chat or through
``GET /api/clients/{id}/orders``. After every successful order, up to three in-stock
products are recommended: from the categories of the client's past orders and of the
current order, never the product just ordered, preferring products the client has
not bought yet.
"""

from sqlalchemy.orm import Session

from app.database import DEFAULT_PRODUCT_CATEGORY, Client, Order, Product
from app.identity import normalize_name
from app.locales import get_messages
from app.schemas import Role

MAX_RECOMMENDATIONS = 3
# Most orders listed in a chat reply; the API returns all of them.
MAX_ORDERS_IN_REPLY = 10

STAFF_ROLES: frozenset[Role] = frozenset({"operator", "manager"})


def find_client_by_name(db: Session, name: str) -> Client | None:
    normalized = normalize_name(name)
    if not normalized:
        return None
    return db.query(Client).filter(Client.normalized_name == normalized).first()


def client_orders(db: Session, client_id: int) -> list[Order]:
    """Return the client's orders, newest first."""
    return (
        db.query(Order)
        .filter(Order.client_id == client_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .all()
    )


def recommend_products(
    db: Session,
    client_id: int,
    current_product_id: int | None = None,
    limit: int = MAX_RECOMMENDATIONS,
) -> list[Product]:
    """Return in-stock products similar to what the client ordered (now and before).

    Candidates share a category with the current order or the client's past orders and
    are never the product just ordered. Products the client has not bought come first,
    then those in the current order's category, then those closest in price to it.
    """
    bought_ids = {
        product_id
        for (product_id,) in db.query(Order.product_id).filter(Order.client_id == client_id)
        if product_id is not None
    }
    current = db.get(Product, current_product_id) if current_product_id is not None else None
    reference_ids = bought_ids | ({current.id} if current is not None else set())
    if not reference_ids:
        return []
    categories = {
        category
        for (category,) in db.query(Product.category).filter(Product.id.in_(reference_ids))
        if category != DEFAULT_PRODUCT_CATEGORY
    }
    if not categories:
        return []

    query = db.query(Product).filter(Product.category.in_(categories), Product.stock_quantity > 0)
    if current is not None:
        query = query.filter(Product.id != current.id)
    candidates = query.all()

    reference_price = float(current.price or 0.0) if current is not None else None

    def rank(product: Product) -> tuple[bool, bool, float, str]:
        same_category = current is not None and product.category == current.category
        distance = (
            abs(float(product.price or 0.0) - reference_price) if reference_price is not None else 0.0
        )
        return (product.id in bought_ids, not same_category, distance, product.normalized_name)

    return sorted(candidates, key=rank)[:limit]


def recommendations_text(products: list[Product], role: Role, locale: str) -> str:
    """Return the sentence listing recommended products, or "" if there are none.

    Staff also see stock and price; customers only see product names.
    """
    if not products:
        return ""
    replies = get_messages(locale)
    if role in STAFF_ROLES:
        items = [
            replies["catalog_item"].format(
                product=p.name, quantity=p.stock_quantity, price=f"{float(p.price or 0.0):.2f}"
            )
            for p in products
        ]
    else:
        items = [p.name for p in products]
    return replies["recommendations"].format(items=", ".join(items))


def with_recommendations(
    reply: str, db: Session, client_id: int, product_id: int | None, role: Role, locale: str
) -> str:
    """Append recommendations to an order confirmation."""
    suggestion = recommendations_text(
        recommend_products(db, client_id, product_id), role, locale
    )
    return f"{reply} {suggestion}" if suggestion else reply


def order_history_reply(db: Session, client_name: str, locale: str) -> str:
    """Return a localized summary of the client's orders and recommendations (staff only)."""
    replies = get_messages(locale)
    client = find_client_by_name(db, client_name)
    if client is None:
        return replies["history_client_not_found"].format(client=client_name)
    orders = client_orders(db, client.id)
    if not orders:
        return replies["history_empty"].format(client=client.name)

    items = "; ".join(
        replies["history_item"].format(
            order_id=order.id,
            date=order.created_at.strftime("%Y-%m-%d") if order.created_at else "-",
            quantity=order.quantity,
            product=order.product_name,
            total=f"{order.total_price:.2f}",
            status=order.status,
        )
        for order in orders[:MAX_ORDERS_IN_REPLY]
    )
    key = "history_list" if len(orders) <= MAX_ORDERS_IN_REPLY else "history_list_latest"
    reply = replies[key].format(
        client=client.name, count=len(orders), shown=MAX_ORDERS_IN_REPLY, items=items
    )
    suggestion = recommendations_text(recommend_products(db, client.id), "operator", locale)
    return f"{reply} {suggestion}" if suggestion else reply

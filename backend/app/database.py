from collections.abc import Generator
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    Column,
    create_engine,
    DateTime,
    Float,
    ForeignKey,
    inspect,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Session, declarative_base, sessionmaker, validates

from app.identity import normalize_name

# Category given to products that have none, e.g. rows created before US-13.
DEFAULT_PRODUCT_CATEGORY = "Altele"

# Automatically creates the local crm.db file in the container/folder
SQLALCHEMY_DATABASE_URL = "sqlite:///./crm.db"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Client model skeleton - teammates can add new columns here
class Client(Base):
    __tablename__ = "clients"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    email = Column(String, unique=True, index=True, nullable=True)
    phone = Column(String, unique=True, index=True, nullable=True)
    normalized_name = Column(String, index=True, nullable=True)

class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="check_order_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="check_order_unit_price_nonnegative"),
        CheckConstraint("total_price >= 0", name="check_order_total_price_nonnegative"),
    )

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True, index=True)
    product_name = Column(String, nullable=False, default="")
    quantity = Column(Integer, nullable=False, default=1)
    unit_price = Column(Float, nullable=False, default=0.0)
    total_price = Column(Float, nullable=False, default=0.0)
    description = Column(String, nullable=True)
    status = Column(String, nullable=False, default="Nouă")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("stock_quantity >= 0", name="check_product_stock_nonnegative"),
        CheckConstraint("price >= 0", name="check_product_price_nonnegative"),
        UniqueConstraint("normalized_name", name="uq_products_normalized_name"),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    normalized_name = Column(String, index=True, nullable=False)
    stock_quantity = Column(Integer, nullable=False, default=0)
    # Unit price in RON.
    price = Column(Float, nullable=False, default=0.0)
    # Products in the same category are offered as alternatives when stock runs out (US-13).
    category = Column(String, nullable=False, default=DEFAULT_PRODUCT_CATEGORY)

    @validates("name")
    def normalize_product_name(self, _key: str, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Product name must not be blank")
        self.normalized_name = normalize_name(cleaned)
        return cleaned


def init_db():
    inspector = inspect(engine)
    if inspector.has_table("clients"):
        columns = {column["name"] for column in inspector.get_columns("clients")}
        with engine.begin() as connection:
            if "phone" not in columns:
                connection.execute(text("ALTER TABLE clients ADD COLUMN phone VARCHAR"))
            if "normalized_name" not in columns:
                connection.execute(
                    text("ALTER TABLE clients ADD COLUMN normalized_name VARCHAR")
                )

    if inspector.has_table("products"):
        columns = {column["name"] for column in inspector.get_columns("products")}
        if "price" not in columns:
            # Products created before US-08 had no price; they default to 0.
            with engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE products ADD COLUMN price FLOAT NOT NULL DEFAULT 0")
                )
        if "category" not in columns:
            _add_product_categories()

    if inspector.has_table("orders"):
        columns = {column["name"] for column in inspector.get_columns("orders")}
        with engine.begin() as connection:
            if "product_id" not in columns:
                connection.execute(text("ALTER TABLE orders ADD COLUMN product_id INTEGER"))
            if "product_name" not in columns:
                connection.execute(
                    text("ALTER TABLE orders ADD COLUMN product_name VARCHAR NOT NULL DEFAULT ''")
                )
            if "quantity" not in columns:
                connection.execute(
                    text("ALTER TABLE orders ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1")
                )
            if "unit_price" not in columns:
                connection.execute(
                    text("ALTER TABLE orders ADD COLUMN unit_price FLOAT NOT NULL DEFAULT 0")
                )
            if "total_price" not in columns:
                connection.execute(
                    text("ALTER TABLE orders ADD COLUMN total_price FLOAT NOT NULL DEFAULT 0")
                )
            if "created_at" not in columns:
                connection.execute(text("ALTER TABLE orders ADD COLUMN created_at DATETIME"))
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        rows = connection.execute(
            text("SELECT id, name FROM clients WHERE normalized_name IS NULL")
        ).fetchall()
        for client_id, name in rows:
            normalized_name = normalize_name(name) if name else None
            connection.execute(
                text("UPDATE clients SET normalized_name = :name WHERE id = :id"),
                {"name": normalized_name, "id": client_id},
            )


def _add_product_categories() -> None:
    """Add the category column (US-13), filled from the demo catalog by product name.

    Products that are not in the demo catalog get the default category.
    """
    # Imported here because the inventory service itself imports this module.
    from app.inventory_service import load_demo_products

    categories = {
        normalize_name(item["name"]): item["category"] for item in load_demo_products()
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE products ADD COLUMN category VARCHAR NOT NULL "
                f"DEFAULT '{DEFAULT_PRODUCT_CATEGORY}'"
            )
        )
        rows = connection.execute(text("SELECT id, normalized_name FROM products")).fetchall()
        for product_id, normalized_name in rows:
            category = categories.get(normalized_name)
            if category is not None:
                connection.execute(
                    text("UPDATE products SET category = :category WHERE id = :id"),
                    {"category": category, "id": product_id},
                )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
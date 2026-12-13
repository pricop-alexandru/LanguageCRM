"""Load the demo product catalog into the local database.

Usage (from ``backend/``): ``uv run python -m app.seed``. Safe to run repeatedly:
products that already exist (by normalized name) are not duplicated or changed.
"""

from app.database import SessionLocal, init_db
from app.inventory_service import seed_products


def main() -> None:
    init_db()
    with SessionLocal() as db:
        inserted = seed_products(db)
    print(f"Seeded {inserted} new product(s).")


if __name__ == "__main__":
    main()

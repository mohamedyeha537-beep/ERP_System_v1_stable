"""تقييد كتالوج مستخدم الفندق على مستلزمات مخزن الفندق."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.authz.models import User
from modules.catalog.models import Product, ProductKind
from modules.hotel.supply_models import HOTEL_SUPPLY_NOTE
from modules.hotel.supply_service import ensure_hotel_warehouse, list_hotel_supply_stock
from modules.inventory.service import ensure_balance_row
from modules.platform.business_domain import is_hotel_scope_user


def hotel_catalog_only(user: User | None) -> bool:
    return is_hotel_scope_user(user)


def hotel_catalog_product_ids(db: Session) -> set[int]:
    return {
        int(row["product"].id)
        for row in list_hotel_supply_stock(db)
        if row.get("product") is not None
    }


def hotel_catalog_allows_product(db: Session, user: User | None, product_id: int) -> bool:
    if not hotel_catalog_only(user):
        return True
    return int(product_id) in hotel_catalog_product_ids(db)


def hotel_unit_used_outside_hotel(db: Session, unit_name: str) -> bool:
    name = (unit_name or "").strip()
    if not name:
        return False
    hotel_ids = hotel_catalog_product_ids(db)
    stmt = select(Product.id).where(Product.unit == name)
    if hotel_ids:
        stmt = stmt.where(Product.id.notin_(hotel_ids))
    return db.execute(stmt.limit(1)).scalar_one_or_none() is not None


def attach_hotel_catalog_product(db: Session, product: Product) -> Product:
    """يثبّت الصنف كمستلزم فندق ويربطه بمخزن الفندق."""
    product.kind = ProductKind.STOCK_ONLY
    product.show_in_pos = False
    product.show_in_shop = False
    product.sell_price = None
    product.is_active = True
    if not (product.notes or "").strip():
        product.notes = HOTEL_SUPPLY_NOTE
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    ensure_balance_row(db, int(product.id), int(hotel.id))
    db.flush()
    return product

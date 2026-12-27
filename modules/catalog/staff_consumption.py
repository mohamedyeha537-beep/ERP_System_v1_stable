"""أصناف استهلاك الموظفين: جلسة البيع فقط، والتكلفة لا تُحصَّل من الكاشير."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.catalog.models import Product, ProductCategory

STAFF_MEAL_NAME = "وجبة الموظفين"
STAFF_COFFEE_NAME = "قهوة الموظفين"
STAFF_MEAL_SKU = "STAFF-MEAL"
STAFF_COFFEE_SKU = "STAFF-COFFEE"
STAFF_CONSUMPTION_CATEGORY = "استهلاك الموظفين"
STAFF_CONSUMPTION_NOTES = (
    "التكلفة يحددها الأدمن من كرت الصنف. تُخصم من المخزون ولا تُحتسب ضمن إيراد الكاشير."
)
STAFF_SKUS = frozenset({STAFF_MEAL_SKU, STAFF_COFFEE_SKU})
ZERO_MONEY = Decimal("0.000")


def product_is_staff_consumption(product: Product | None) -> bool:
    if product is None:
        return False
    sku = (getattr(product, "sku", None) or "").strip()
    return sku in STAFF_SKUS


def charged_line_total(
    product: Product | None,
    quantity: Decimal,
    unit_price: Decimal,
) -> Decimal:
    if product_is_staff_consumption(product):
        return ZERO_MONEY
    return (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(Decimal("0.001"))


def staff_line_cost(quantity: Decimal, unit_price: Decimal) -> Decimal:
    return (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(Decimal("0.001"))


def _root_category_named(db: Session, name_ar: str) -> ProductCategory | None:
    return db.scalar(
        select(ProductCategory)
        .where(
            ProductCategory.name_ar == name_ar,
            ProductCategory.parent_id.is_(None),
        )
        .limit(1)
    )


def ensure_staff_consumption_category(db: Session) -> ProductCategory:
    from modules.catalog.service import _apply_pos_only_category_flags

    category = _root_category_named(db, STAFF_CONSUMPTION_CATEGORY)
    if category is None:
        category = ProductCategory(
            name_ar=STAFF_CONSUMPTION_CATEGORY,
            parent_id=None,
            sort_order=6,
            color_hex="#7c3aed",
            show_in_pos=True,
            show_in_shop=False,
            show_in_browse_menu=False,
            show_in_table_menu=False,
            show_in_room_menu=False,
        )
        db.add(category)
        db.flush()
        return category
    _apply_pos_only_category_flags(category)
    db.flush()
    return category


def _ensure_staff_sku_product(
    db: Session,
    *,
    name_ar: str,
    sku: str,
    category_id: int,
) -> Product:
    from modules.catalog.models import ProductKind

    product = db.scalar(select(Product).where(Product.sku == sku).limit(1))
    if product is None:
        product = Product(
            name_ar=name_ar,
            sku=sku,
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=None,
            is_active=True,
            show_in_pos=True,
            show_in_shop=False,
            pos_only=True,
            notes=STAFF_CONSUMPTION_NOTES,
            category_id=category_id,
        )
        db.add(product)
        db.flush()
        return product
    product.kind = ProductKind.FINAL_SELLABLE
    product.show_in_shop = False
    product.pos_only = True
    product.category_id = category_id
    product.sku = sku
    if not (product.notes or "").strip():
        product.notes = STAFF_CONSUMPTION_NOTES
    db.flush()
    return product


def ensure_staff_consumption_products(db: Session) -> list[Product]:
    """ينشئ وجبة الموظفين وقهوة الموظفين دون مسح تكلفة الأدمن."""
    category = ensure_staff_consumption_category(db)
    meal = _ensure_staff_sku_product(
        db,
        name_ar=STAFF_MEAL_NAME,
        sku=STAFF_MEAL_SKU,
        category_id=int(category.id),
    )
    coffee = _ensure_staff_sku_product(
        db,
        name_ar=STAFF_COFFEE_NAME,
        sku=STAFF_COFFEE_SKU,
        category_id=int(category.id),
    )
    return [meal, coffee]


def lock_staff_consumption_catalog_fields(product: Product) -> None:
    """يثبّت هوية صنف الاستهلاك بعد حفظ كرت الصنف."""
    if not product_is_staff_consumption(product):
        return
    sku = (product.sku or "").strip()
    if sku == STAFF_MEAL_SKU:
        product.name_ar = STAFF_MEAL_NAME
    elif sku == STAFF_COFFEE_SKU:
        product.name_ar = STAFF_COFFEE_NAME
    product.pos_only = True
    product.show_in_shop = False
    product.show_in_pos = True

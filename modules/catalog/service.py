from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.catalog.bom_explosion import BomExplosionError, can_have_bom, would_create_bom_cycle
from modules.catalog.models import BillOfMaterialsLine, Product, ProductCategory, ProductKind, ProductUnit


class CatalogError(Exception):
    pass


DEFAULT_UNITS: tuple[tuple[str, int], ...] = (
    ("قطعة", 10),
    ("جرام", 20),
    ("كيلو جرام", 30),
    ("لتر", 40),
    ("ملي لتر", 50),
)


def ensure_default_units(db: Session) -> None:
    existing = {u.name_ar for u in db.scalars(select(ProductUnit)).all()}
    created = False
    for name_ar, sort_order in DEFAULT_UNITS:
        if name_ar in existing:
            continue
        db.add(ProductUnit(name_ar=name_ar, sort_order=sort_order))
        created = True
    if created:
        db.commit()


def assert_barcode_available(db: Session, barcode: str | None, exclude_product_id: int | None = None) -> None:
    if not barcode or not barcode.strip():
        return
    b = barcode.strip()
    stmt = select(Product).where(Product.barcode == b)
    if exclude_product_id is not None:
        stmt = stmt.where(Product.id != exclude_product_id)
    if db.execute(stmt.limit(1)).scalar_one_or_none() is not None:
        raise CatalogError("الباركود مستخدم لصنف آخر.")


def validate_bom_line(db: Session, parent: Product, component_id: int, qty: Decimal) -> None:
    if not can_have_bom(parent):
        raise CatalogError("وصفة التركيب مسموحة للمنتج النهائي أو المخزني الوسيط (مثل الصوص).")
    if qty <= 0:
        raise CatalogError("الكمية يجب أن تكون أكبر من صفر.")
    if parent.id == component_id:
        raise CatalogError("لا يمكن أن يكون المنتج مكوّناً لنفسه.")
    comp = db.get(Product, component_id)
    if comp is None:
        raise CatalogError("المكوّن غير موجود.")
    if comp.kind not in (ProductKind.STOCK_ONLY, ProductKind.FINAL_SELLABLE):
        raise CatalogError("المكوّن يجب أن يكون صنفاً مخزنياً أو منتجاً نهائياً بسيطاً قابلاً للتوريد.")
    if would_create_bom_cycle(db, parent.id, component_id):
        raise CatalogError("هذا المكوّن يُنشئ دورة في وصفة التركيب.")


def load_pos_hidden_category_ids(db: Session) -> frozenset[int]:
    """معرّفات الفئات المخفية عن جلسة البيع (الفئة أو أي أب لها show_in_pos=False)."""
    rows = list(db.scalars(select(ProductCategory)).all())
    by_id = {c.id: c for c in rows}
    hidden: set[int] = set()
    for c in rows:
        cur: ProductCategory | None = c
        visible = True
        while cur is not None:
            if not cur.show_in_pos:
                visible = False
                break
            cur = by_id.get(cur.parent_id) if cur.parent_id else None
        if not visible:
            hidden.add(c.id)
    return frozenset(hidden)


BIRTHDAY_SERVICE_NAME = "سرفيس عيد ميلاد"
BIRTHDAY_SERVICE_SKU = "BDAY-SERVICE"
BIRTHDAY_SERVICE_NOTES = (
    "السعر يحدده الأدمن من كرت الصنف. متاح في جلسة البيع فقط "
    "وغير معروض في الموقع أو كتالوج الشقق أو الطاولات."
)

WELCOME_DRINK_NAME = "welcome drink"
WELCOME_FOOD_NAME = "welcome food"
WELCOME_DRINK_SKU = "WELCOME-DRINK"
WELCOME_FOOD_SKU = "WELCOME-FOOD"
WELCOME_CATEGORY_NAME = "ترحيب"
LEGACY_WELCOME_CATEGORY_NAME = "ترحيب الكاشير"
BIRTHDAY_CATEGORY_NAME = BIRTHDAY_SERVICE_NAME
WELCOME_POS_NOTES = (
    "السعر يحدده الأدمن من كرت الصنف. متاح في جلسة البيع فقط "
    "وغير معروض في الموقع أو كتالوج الشقق أو الطاولات."
)


def product_is_pos_only(product: Product) -> bool:
    return bool(getattr(product, "pos_only", False))


def pos_visible_product_criteria(
    *, hidden_category_ids: frozenset[int] | None = None
):
    """شروط عرض الصنف في كatalog نقطة البيع."""
    from sqlalchemy import or_

    crit: list = [
        Product.kind == ProductKind.FINAL_SELLABLE,
        Product.is_active.is_(True),
        Product.show_in_pos.is_(True),
    ]
    if hidden_category_ids:
        crit.append(
            or_(
                Product.category_id.is_(None),
                Product.category_id.notin_(hidden_category_ids),
            )
        )
    return tuple(crit)


def stay_portal_product_criteria(
    *, hidden_category_ids: frozenset[int] | None = None
):
    """أصناف بوابة النزيل: ظاهرة للكاشير وليست حصرية لجلسة البيع."""
    return pos_visible_product_criteria(hidden_category_ids=hidden_category_ids) + (
        Product.pos_only.is_(False),
    )


def assert_product_sellable(product: Product) -> None:
    if product.kind != ProductKind.FINAL_SELLABLE:
        raise CatalogError("لا يُباع هذا الصنف مباشرة من نقطة البيع.")
    if not product.show_in_pos:
        raise CatalogError("هذا الصنف غير معروض في جلسة البيع.")


def assert_product_customer_channel_allowed(product: Product) -> None:
    """يرفض الطلب الذاتي من الموقع/الطاولة/الشقة لأصناف جلسة البيع فقط."""
    if product_is_pos_only(product):
        raise CatalogError("هذا الصنف متاح في جلسة البيع فقط.")


def missing_sell_price_message(product: Product) -> str:
    from modules.catalog.staff_consumption import product_is_staff_consumption

    if product_is_staff_consumption(product):
        return "تكلفة هذا الصنف يحددها الأدمن من كرت الصنف."
    if product_is_pos_only(product) or (product.name_ar or "").strip() == BIRTHDAY_SERVICE_NAME:
        return "سعر هذا الصنف يحدده الأدمن من كرت الصنف."
    return "لا يوجد سعر بيع لهذا الصنف."


def _root_category_named(db: Session, name_ar: str) -> ProductCategory | None:
    return db.scalar(
        select(ProductCategory)
        .where(
            ProductCategory.name_ar == name_ar,
            ProductCategory.parent_id.is_(None),
        )
        .limit(1)
    )


def _apply_pos_only_category_flags(category: ProductCategory) -> None:
    category.show_in_pos = True
    category.show_in_shop = False
    category.show_in_browse_menu = False
    category.show_in_table_menu = False
    category.show_in_room_menu = False


def ensure_birthday_service_category(db: Session) -> ProductCategory:
    """فئة سرفيس عيد الميلاد على شريط الكاشير، مخفية عن قنوات الزبون."""
    category = _root_category_named(db, BIRTHDAY_CATEGORY_NAME)
    if category is None:
        category = ProductCategory(
            name_ar=BIRTHDAY_CATEGORY_NAME,
            parent_id=None,
            sort_order=4,
            color_hex="#b45309",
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


def ensure_birthday_service_product(db: Session) -> Product:
    """ينشئ سرفيس عيد الميلاد إن لم يوجد، ويثبّت ظهوره في جلسة البيع فقط دون مسح سعر الأدمن."""
    category = ensure_birthday_service_category(db)
    product = db.scalar(
        select(Product).where(Product.name_ar == BIRTHDAY_SERVICE_NAME).limit(1)
    )
    if product is None:
        product = Product(
            name_ar=BIRTHDAY_SERVICE_NAME,
            sku=BIRTHDAY_SERVICE_SKU,
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=None,
            is_active=True,
            show_in_pos=True,
            show_in_shop=False,
            pos_only=True,
            notes=BIRTHDAY_SERVICE_NOTES,
            category_id=int(category.id),
        )
        db.add(product)
        db.flush()
        return product
    product.kind = ProductKind.FINAL_SELLABLE
    product.is_active = True
    product.show_in_pos = True
    product.show_in_shop = False
    product.pos_only = True
    product.category_id = int(category.id)
    if not (product.sku or "").strip():
        product.sku = BIRTHDAY_SERVICE_SKU
    if not (product.notes or "").strip():
        product.notes = BIRTHDAY_SERVICE_NOTES
    db.flush()
    return product


def _hide_extra_tarhib_from_pos(db: Session, extra: ProductCategory, keep_id: int) -> None:
    """يخفي فئة «ترحيب» الزائدة عن الكاشير ويبقي أصنافها العامة كما هي."""
    if int(extra.id) == int(keep_id):
        return
    welcome_ids = {
        int(pid)
        for pid in db.scalars(
            select(Product.id).where(
                Product.category_id == int(extra.id),
                Product.sku.in_((WELCOME_DRINK_SKU, WELCOME_FOOD_SKU)),
            )
        ).all()
    }
    if welcome_ids:
        for product in db.scalars(select(Product).where(Product.id.in_(welcome_ids))).all():
            product.category_id = int(keep_id)
    extra.show_in_pos = False
    remaining = db.scalar(
        select(Product.id).where(Product.category_id == int(extra.id)).limit(1)
    )
    child = db.scalar(
        select(ProductCategory.id).where(ProductCategory.parent_id == int(extra.id)).limit(1)
    )
    if remaining is None and child is None and not extra.delete_protected:
        db.delete(extra)
    db.flush()


def ensure_welcome_pos_category(db: Session) -> ProductCategory:
    """فئة ترحيب ظاهرة في جلسة البيع ومخفية عن قنوات الزبون، باسم «ترحيب» فقط."""
    category = _root_category_named(db, LEGACY_WELCOME_CATEGORY_NAME)
    if category is None:
        named_rows = list(
            db.scalars(
                select(ProductCategory).where(
                    ProductCategory.name_ar == WELCOME_CATEGORY_NAME,
                    ProductCategory.parent_id.is_(None),
                )
            ).all()
        )
        for row in named_rows:
            welcome_here = db.scalar(
                select(Product.id)
                .where(
                    Product.category_id == int(row.id),
                    Product.sku.in_((WELCOME_DRINK_SKU, WELCOME_FOOD_SKU)),
                )
                .limit(1)
            )
            if welcome_here is not None:
                category = row
                break
        if category is None:
            category = next((row for row in named_rows if not row.show_in_shop), None)
    if category is None:
        category = ProductCategory(
            name_ar=WELCOME_CATEGORY_NAME,
            parent_id=None,
            sort_order=5,
            color_hex="#0f766e",
            show_in_pos=True,
            show_in_shop=False,
            show_in_browse_menu=False,
            show_in_table_menu=False,
            show_in_room_menu=False,
        )
        db.add(category)
        db.flush()
    category.name_ar = WELCOME_CATEGORY_NAME
    _apply_pos_only_category_flags(category)
    db.flush()
    extras = list(
        db.scalars(
            select(ProductCategory).where(
                ProductCategory.parent_id.is_(None),
                ProductCategory.name_ar == WELCOME_CATEGORY_NAME,
                ProductCategory.id != int(category.id),
            )
        ).all()
    )
    for extra in extras:
        _hide_extra_tarhib_from_pos(db, extra, int(category.id))
    db.flush()
    return category


def _sku_taken_by_other(db: Session, sku: str, exclude_product_id: int | None) -> bool:
    stmt = select(Product.id).where(Product.sku == sku)
    if exclude_product_id is not None:
        stmt = stmt.where(Product.id != exclude_product_id)
    return db.execute(stmt.limit(1)).scalar_one_or_none() is not None


def _find_welcome_pos_product(db: Session, *, name_ar: str, sku: str) -> Product | None:
    by_sku = db.scalar(select(Product).where(Product.sku == sku).limit(1))
    if by_sku is not None:
        return by_sku
    named = db.scalar(select(Product).where(Product.name_ar == name_ar).limit(1))
    if named is None:
        return None
    existing_sku = (named.sku or "").strip()
    if existing_sku and existing_sku != sku:
        return None
    return named


def _ensure_pos_only_named_product(
    db: Session,
    *,
    name_ar: str,
    sku: str,
    notes: str,
    category_id: int | None,
) -> Product:
    product = _find_welcome_pos_product(db, name_ar=name_ar, sku=sku)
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
            notes=notes,
            category_id=category_id,
        )
        db.add(product)
        db.flush()
        return product
    product.kind = ProductKind.FINAL_SELLABLE
    product.is_active = True
    product.show_in_pos = True
    product.show_in_shop = False
    product.pos_only = True
    if category_id is not None:
        product.category_id = category_id
    if not (product.sku or "").strip() and not _sku_taken_by_other(db, sku, product.id):
        product.sku = sku
    if not (product.notes or "").strip():
        product.notes = notes
    db.flush()
    return product


def ensure_welcome_pos_products(db: Session) -> list[Product]:
    """ينشئ welcome drink وwelcome food لجلسة البيع فقط دون مسح سعر الأدمن."""
    category = ensure_welcome_pos_category(db)
    drink = _ensure_pos_only_named_product(
        db,
        name_ar=WELCOME_DRINK_NAME,
        sku=WELCOME_DRINK_SKU,
        notes=WELCOME_POS_NOTES,
        category_id=int(category.id),
    )
    food = _ensure_pos_only_named_product(
        db,
        name_ar=WELCOME_FOOD_NAME,
        sku=WELCOME_FOOD_SKU,
        notes=WELCOME_POS_NOTES,
        category_id=int(category.id),
    )
    return [drink, food]


def assert_product_pos_category_visible(
    db: Session, product: Product
) -> None:
    """يرفض البيع إن كانت فئة الصنف (أو أحد أسلافها) مخفية عن جلسة البيع."""
    if product.category_id is None:
        return
    if product.category_id in load_pos_hidden_category_ids(db):
        raise CatalogError("فئة هذا الصنف غير معروضة في جلسة البيع.")


def is_composite_product(db: Session, product_id: int) -> bool:
    """منتج مركّب = له بنود وصفة تركيب (BOM) وبالتالي يُصنَّع داخلياً.
    لا يُشترى ولا يدخل في المخزون كصنف مستقل (مكوّناته فقط هي ما يُتابَع)."""
    found = db.execute(
        select(BillOfMaterialsLine.id)
        .where(BillOfMaterialsLine.parent_product_id == product_id)
        .limit(1)
    ).scalar_one_or_none()
    return found is not None


def list_stockable_products(db: Session) -> list[Product]:
    """الأصناف القابلة للتوريد للمخزن — مكوّنات المخزون فقط (STOCK_ONLY).

    المنتجات النهائية للبيع/التحضير لا تُشترى كأصناف؛ يُشترى مكوّناتها.
    """
    stmt = (
        select(Product)
        .where(Product.is_active.is_(True))
        .where(Product.kind == ProductKind.STOCK_ONLY)
        .order_by(Product.name_ar)
    )
    return list(db.scalars(stmt).all())


def clear_final_direct_purchase_flags(db: Session) -> int:
    """يلغي تفعيل الشراء المباشر على كل منتج نهائي — يمنع ظهورها في فاتورة الشراء."""
    rows = list(
        db.scalars(
            select(Product).where(
                Product.kind == ProductKind.FINAL_SELLABLE,
                Product.direct_purchase_enabled.is_(True),
            )
        ).all()
    )
    for p in rows:
        p.direct_purchase_enabled = False
    if rows:
        db.flush()
    return len(rows)


def unit_name_is_numeric(name: str) -> bool:
    raw = (name or "").strip().replace(",", ".").replace("٫", ".")
    if not raw:
        return False
    try:
        float(raw)
    except ValueError:
        return False
    return True


def ensure_named_unit(db: Session, name_ar: str) -> ProductUnit:
    name = (name_ar or "").strip()
    if not name:
        raise CatalogError("اسم الوحدة مطلوب.")
    if unit_name_is_numeric(name):
        raise CatalogError("وحدة القياس يجب أن تكون اسماً مثل قطعة أو لتر، وليست رقماً.")
    if len(name) > 32:
        raise CatalogError("اسم الوحدة طويل جداً.")
    existing = db.execute(
        select(ProductUnit).where(ProductUnit.name_ar == name)
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    unit = ProductUnit(name_ar=name, sort_order=100)
    db.add(unit)
    db.flush()
    return unit


def assert_unit_can_delete(db: Session, unit_name: str) -> None:
    in_use = db.execute(select(Product.id).where(Product.unit == unit_name).limit(1)).scalar_one_or_none()
    if in_use is not None:
        raise CatalogError("لا يمكن حذف الوحدة لأنها مستخدمة في أصناف حالية.")


def rename_product_unit(
    db: Session, unit_id: int, *, name_ar: str, sort_order: int
) -> ProductUnit:
    unit = db.get(ProductUnit, int(unit_id))
    if unit is None:
        raise CatalogError("الوحدة غير موجودة.")
    name = (name_ar or "").strip()
    if not name:
        raise CatalogError("اسم الوحدة مطلوب.")
    if unit_name_is_numeric(name):
        raise CatalogError("وحدة القياس يجب أن تكون اسماً مثل قطعة أو لتر، وليست رقماً.")
    clash = db.execute(
        select(ProductUnit).where(
            ProductUnit.name_ar == name, ProductUnit.id != int(unit.id)
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise CatalogError("الوحدة موجودة مسبقاً.")
    old_name = unit.name_ar
    unit.name_ar = name
    unit.sort_order = int(sort_order)
    if old_name != name:
        products = list(db.scalars(select(Product).where(Product.unit == old_name)).all())
        for product in products:
            product.unit = name
    db.flush()
    return unit


@dataclass
class ProductUsage:
    sale_lines: int = 0
    purchase_lines: int = 0
    return_lines: int = 0
    stock_movements: int = 0
    bom_as_component: int = 0

    @property
    def has_activity(self) -> bool:
        return (
            self.sale_lines
            + self.purchase_lines
            + self.return_lines
            + self.stock_movements
            + self.bom_as_component
        ) > 0


def product_usage(db: Session, product_id: int) -> ProductUsage:
    from modules.inventory.models import StockMovement
    from modules.payments.models import PurchaseLine
    from modules.refunds.models import SaleReturnLine
    from modules.sales.models import SaleLine

    return ProductUsage(
        sale_lines=int(
            db.scalar(select(func.count()).select_from(SaleLine).where(SaleLine.product_id == product_id))
            or 0
        ),
        purchase_lines=int(
            db.scalar(
                select(func.count()).select_from(PurchaseLine).where(PurchaseLine.product_id == product_id)
            )
            or 0
        ),
        return_lines=int(
            db.scalar(
                select(func.count())
                .select_from(SaleReturnLine)
                .where(SaleReturnLine.product_id == product_id)
            )
            or 0
        ),
        stock_movements=int(
            db.scalar(
                select(func.count())
                .select_from(StockMovement)
                .where(StockMovement.product_id == product_id)
            )
            or 0
        ),
        bom_as_component=int(
            db.scalar(
                select(func.count())
                .select_from(BillOfMaterialsLine)
                .where(BillOfMaterialsLine.component_product_id == product_id)
            )
            or 0
        ),
    )


def product_delete_block_reason(db: Session, product_id: int) -> str | None:
    u = product_usage(db, product_id)
    if u.sale_lines:
        return "مُستخدم في فواتير بيع."
    if u.purchase_lines:
        return "مُستخدم في فواتير شراء."
    if u.return_lines:
        return "مُستخدم في مرتجعات."
    if u.stock_movements:
        return "له حركات مخزون."
    if u.bom_as_component:
        return "مكوّن في وصفات تركيب أخرى."
    return None


def bulk_product_deletable(db: Session, product_ids: list[int]) -> dict[int, bool]:
    """تحديد قابلية الحذف لمجموعة أصناف — 5 استعلامات بدلاً من 5×N."""
    if not product_ids:
        return {}
    ids = list({int(x) for x in product_ids})
    blocked: set[int] = set()
    from modules.inventory.models import StockMovement
    from modules.payments.models import PurchaseLine
    from modules.refunds.models import SaleReturnLine
    from modules.sales.models import SaleLine

    usage_sources = (
        select(SaleLine.product_id).where(SaleLine.product_id.in_(ids)),
        select(PurchaseLine.product_id).where(PurchaseLine.product_id.in_(ids)),
        select(SaleReturnLine.product_id).where(SaleReturnLine.product_id.in_(ids)),
        select(StockMovement.product_id).where(StockMovement.product_id.in_(ids)),
        select(BillOfMaterialsLine.component_product_id).where(
            BillOfMaterialsLine.component_product_id.in_(ids)
        ),
    )
    for src in usage_sources:
        blocked.update(int(x) for x in db.scalars(src.distinct()).all())
    return {pid: pid not in blocked for pid in ids}


def delete_product(db: Session, product: Product) -> None:
    reason = product_delete_block_reason(db, product.id)
    if reason:
        raise CatalogError(f"لا يمكن حذف «{product.name_ar}»: {reason}")
    db.delete(product)


@dataclass
class BulkProductsResult:
    updated: int = 0
    deleted: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def bulk_apply_products(db: Session, product_ids: list[int], action: str) -> BulkProductsResult:
    result = BulkProductsResult()
    if not product_ids:
        result.errors.append("لم يُحدَّد أي صنف.")
        return result
    allowed = {
        "hide_pos",
        "show_pos",
        "hide_shop",
        "show_shop",
        "stock_only",
        "deactivate",
        "delete",
    }
    if action not in allowed:
        result.errors.append("إجراء غير معروف.")
        return result

    products = list(
        db.scalars(select(Product).where(Product.id.in_(product_ids)).order_by(Product.id)).all()
    )
    if not products:
        result.errors.append("لم يُعثر على أصناف مطابقة.")
        return result

    for p in products:
        try:
            if action == "hide_pos":
                if p.kind != ProductKind.FINAL_SELLABLE:
                    result.skipped += 1
                    continue
                p.show_in_pos = False
                result.updated += 1
            elif action == "show_pos":
                if p.kind != ProductKind.FINAL_SELLABLE:
                    result.skipped += 1
                    continue
                p.show_in_pos = True
                result.updated += 1
            elif action == "hide_shop":
                if p.kind != ProductKind.FINAL_SELLABLE:
                    result.skipped += 1
                    continue
                p.show_in_shop = False
                result.updated += 1
            elif action == "show_shop":
                if p.kind != ProductKind.FINAL_SELLABLE:
                    result.skipped += 1
                    continue
                if product_is_pos_only(p):
                    result.skipped += 1
                    continue
                p.show_in_shop = True
                result.updated += 1
            elif action == "stock_only":
                p.kind = ProductKind.STOCK_ONLY
                p.show_in_pos = False
                p.show_in_shop = False
                p.direct_purchase_enabled = False
                p.sell_price = None
                result.updated += 1
            elif action == "deactivate":
                p.is_active = False
                p.show_in_pos = False
                p.show_in_shop = False
                p.direct_purchase_enabled = False
                result.updated += 1
            elif action == "delete":
                delete_product(db, p)
                result.deleted += 1
        except CatalogError as e:
            result.skipped += 1
            result.errors.append(str(e))
    db.flush()
    return result


def bulk_fill_reference_costs_from_purchase(
    db: Session, *, overwrite: bool = False
) -> BulkProductsResult:
    """نسخ متوسط سعر الشراء (من فواتير المخزون) إلى التكلفة المرجعية في كرت الصنف."""
    from modules.reporting.queries import avg_unit_cost_per_product

    avg_costs = avg_unit_cost_per_product(db)
    result = BulkProductsResult()
    products = list(db.scalars(select(Product).order_by(Product.id)).all())
    for p in products:
        pid = int(p.id)
        if (
            not overwrite
            and p.reference_unit_cost is not None
            and p.reference_unit_cost > 0
        ):
            result.skipped += 1
            continue
        avg = avg_costs.get(pid)
        if avg is None or avg <= 0:
            result.skipped += 1
            continue
        p.reference_unit_cost = avg
        result.updated += 1
    db.flush()
    return result


def bulk_fill_reference_costs_from_purchase(
    db: Session, *, overwrite: bool = False
) -> BulkProductsResult:
    """نسخ متوسط سعر الشراء (من فواتير المخزون) إلى التكلفة المرجعية في كرت الصنف."""
    from modules.reporting.queries import avg_unit_cost_per_product

    avg_costs = avg_unit_cost_per_product(db)
    result = BulkProductsResult()
    products = list(db.scalars(select(Product).order_by(Product.id)).all())
    for p in products:
        pid = int(p.id)
        if (
            not overwrite
            and p.reference_unit_cost is not None
            and p.reference_unit_cost > 0
        ):
            result.skipped += 1
            continue
        avg = avg_costs.get(pid)
        if avg is None or avg <= 0:
            result.skipped += 1
            continue
        p.reference_unit_cost = avg
        result.updated += 1
    db.flush()
    return result

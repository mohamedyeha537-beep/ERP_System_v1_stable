"""ضوابط فواتير الشراء: مرجع فريد، صورة فوق عتبة، إلزام أمر شراء."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.payments.models import Purchase, PurchaseKind
from modules.settings.service import get_bool, get_setting

SUPPLIER_REF_UNIQUE_KEY = "purchase_supplier_ref_unique"
INVOICE_IMAGE_MIN_AMOUNT_KEY = "purchase_invoice_image_min_amount"
REQUIRE_PO_KEY = "inventory_purchase_require_po"
DEFAULT_IMAGE_MIN = Decimal("500")


def _money_setting(db: Session, key: str, default: Decimal) -> Decimal:
    raw = (get_setting(db, key, str(default)) or str(default)).strip().replace(",", ".")
    try:
        val = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return default
    return val if val >= 0 else default


def supplier_ref_unique_enabled(db: Session) -> bool:
    return get_bool(db, SUPPLIER_REF_UNIQUE_KEY, True)


def invoice_image_min_amount(db: Session) -> Decimal:
    return _money_setting(db, INVOICE_IMAGE_MIN_AMOUNT_KEY, DEFAULT_IMAGE_MIN)


def inventory_purchase_require_po(db: Session) -> bool:
    return get_bool(db, REQUIRE_PO_KEY, False)


def assert_unique_supplier_invoice_ref(
    db: Session,
    *,
    supplier: str | None,
    supplier_invoice_ref: str | None,
    exclude_purchase_id: int | None = None,
) -> None:
    """يمنع تكرار رقم فاتورة المورد لنفس اسم المورد (عند تفعيل الضابط)."""
    if not supplier_ref_unique_enabled(db):
        return
    ref = (supplier_invoice_ref or "").strip()
    name = (supplier or "").strip()
    if not ref or not name:
        return
    stmt = select(func.count(Purchase.id)).where(
        Purchase.kind == PurchaseKind.INVENTORY,
        Purchase.supplier_invoice_ref == ref,
        func.lower(Purchase.supplier) == name.lower(),
    )
    if exclude_purchase_id is not None:
        stmt = stmt.where(Purchase.id != int(exclude_purchase_id))
    cnt = int(db.scalar(stmt) or 0)
    if cnt > 0:
        from modules.payments.service import PaymentsError

        raise PaymentsError(
            f"مرجع فاتورة المورد «{ref}» مسجّل مسبقاً لنفس المورد «{name}»."
        )


def assert_invoice_image_required(
    db: Session,
    *,
    amount: Decimal,
    invoice_image_filename: str | None,
) -> None:
    """يلزم صورة فاتورة إذا تجاوز الإجمالي العتبة (0 = معطّل)."""
    threshold = invoice_image_min_amount(db)
    if threshold <= 0:
        return
    total = Decimal(str(amount or 0))
    if total < threshold:
        return
    if (invoice_image_filename or "").strip():
        return
    from modules.payments.service import PaymentsError

    raise PaymentsError(
        f"صورة فاتورة المورد إلزامية للفواتير من {threshold} د.ل فأكثر."
    )


def assert_po_required_for_stock(
    db: Session,
    *,
    has_product_lines: bool,
    po_id: int | None,
) -> None:
    """إن فُعّل الإعداد: بنود المخزون لا تُدخل إلا عبر أمر شراء/استلام."""
    if not has_product_lines:
        return
    if not inventory_purchase_require_po(db):
        return
    if po_id is not None:
        return
    from modules.payments.service import PaymentsError

    raise PaymentsError(
        "إدخال بضاعة للمخزون يتطلب أمر شراء صادر ثم استلام من "
        "/admin/purchase-orders — أو عطّل «إلزام أمر الشراء» من الإعدادات."
    )


UNIT_COST_JUMP_PCT_KEY = "purchase_unit_cost_jump_pct"
DEFAULT_COST_JUMP_PCT = Decimal("40")


def unit_cost_jump_pct(db: Session) -> Decimal:
    return _money_setting(db, UNIT_COST_JUMP_PCT_KEY, DEFAULT_COST_JUMP_PCT)


def detect_unit_cost_jumps(
    db: Session,
    *,
    lines: list[tuple[int, Decimal]],
) -> list[str]:
    """يقارن سعر الوحدة بآخر شراء للصنف — يعيد رسائل تنبيه (لا يمنع الحفظ)."""
    from modules.catalog.models import Product
    from modules.payments.models import PurchaseLine

    threshold = unit_cost_jump_pct(db)
    if threshold <= 0:
        return []
    warnings: list[str] = []
    for product_id, unit_cost in lines:
        pid = int(product_id)
        cost = Decimal(str(unit_cost or 0))
        if cost <= 0:
            continue
        prev = db.scalar(
            select(PurchaseLine.unit_cost)
            .where(
                PurchaseLine.product_id == pid,
                PurchaseLine.unit_cost > 0,
            )
            .order_by(PurchaseLine.id.desc())
            .limit(1)
        )
        if prev is None:
            continue
        prev_c = Decimal(str(prev))
        if prev_c <= 0:
            continue
        jump = ((cost - prev_c) / prev_c * Decimal("100")).quantize(Decimal("0.1"))
        if jump >= threshold:
            prod = db.get(Product, pid)
            name = (prod.name_ar if prod else None) or f"#{pid}"
            warnings.append(
                f"«{name}»: السعر {cost} أعلى من آخر شراء ({prev_c}) بنسبة {jump}% "
                f"(عتبة التنبيه {threshold}%)."
            )
    return warnings

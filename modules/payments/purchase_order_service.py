"""أوامر الشراء: مسودة → إصدار → استلام (فاتورة مخزون ≤ المتبقي)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import Product, ProductKind
from modules.payments.models import Purchase
from modules.payments.purchase_order_models import (
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseOrderStatus,
)
from modules.payments.service import (
    InventoryPurchaseLineIn,
    PaymentsError,
    record_inventory_purchase,
)


class PurchaseOrderError(Exception):
    pass


Q = Decimal("0.0001")
MONEY = Decimal("0.001")


@dataclass(frozen=True)
class PoLineIn:
    product_id: int
    qty_ordered: Decimal
    unit_cost_est: Decimal = Decimal("0")


def _q(v: Decimal | str | float | int) -> Decimal:
    return Decimal(str(v)).quantize(Q)


def list_purchase_orders(
    db: Session, *, status: PurchaseOrderStatus | None = None, limit: int = 100
) -> list[PurchaseOrder]:
    stmt = (
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.lines).selectinload(PurchaseOrderLine.product))
        .order_by(PurchaseOrder.id.desc())
        .limit(limit)
    )
    if status is not None:
        stmt = stmt.where(PurchaseOrder.status == status)
    return list(db.scalars(stmt).all())


def get_purchase_order(db: Session, order_id: int) -> PurchaseOrder | None:
    return db.scalar(
        select(PurchaseOrder)
        .options(
            selectinload(PurchaseOrder.lines).selectinload(PurchaseOrderLine.product),
            selectinload(PurchaseOrder.warehouse),
        )
        .where(PurchaseOrder.id == int(order_id))
    )


def create_purchase_order(
    db: Session,
    *,
    supplier: str,
    warehouse_id: int,
    lines: list[PoLineIn],
    user_id: int | None,
    supplier_phone: str | None = None,
    note: str | None = None,
) -> PurchaseOrder:
    name = (supplier or "").strip()
    if not name:
        raise PurchaseOrderError("اسم المورّد مطلوب.")
    if not lines:
        raise PurchaseOrderError("أضف بنداً واحداً على الأقل.")
    from modules.inventory.service import resolve_warehouse_id, WarehouseError

    try:
        wid = resolve_warehouse_id(db, warehouse_id)
    except WarehouseError as e:
        raise PurchaseOrderError(str(e)) from e

    pids = [ln.product_id for ln in lines]
    products = {
        p.id: p
        for p in db.scalars(select(Product).where(Product.id.in_(pids))).all()
    }
    order = PurchaseOrder(
        supplier=name,
        supplier_phone=(supplier_phone or "").strip() or None,
        warehouse_id=wid,
        status=PurchaseOrderStatus.DRAFT,
        note=(note or "").strip() or None,
        created_by_id=user_id,
    )
    db.add(order)
    db.flush()
    for i, ln in enumerate(lines):
        qty = _q(ln.qty_ordered)
        if qty <= 0:
            raise PurchaseOrderError("الكمية يجب أن تكون أكبر من صفر.")
        prod = products.get(int(ln.product_id))
        if prod is None:
            raise PurchaseOrderError("صنف غير موجود.")
        if prod.kind == ProductKind.FINAL_SELLABLE and not prod.direct_purchase_enabled:
            raise PurchaseOrderError(
                f"الصنف «{prod.name_ar}» غير مفعّل للشراء المباشر."
            )
        db.add(
            PurchaseOrderLine(
                order_id=order.id,
                product_id=int(ln.product_id),
                qty_ordered=qty,
                qty_received=Decimal("0"),
                unit_cost_est=Decimal(str(ln.unit_cost_est or 0)).quantize(MONEY),
                sort_order=i,
            )
        )
    db.flush()
    db.refresh(order)
    return order


def issue_purchase_order(
    db: Session, order_id: int, *, user_id: int | None
) -> PurchaseOrder:
    order = get_purchase_order(db, order_id)
    if order is None:
        raise PurchaseOrderError("أمر الشراء غير موجود.")
    if order.status != PurchaseOrderStatus.DRAFT:
        raise PurchaseOrderError("يمكن إصدار المسودات فقط.")
    if not order.lines:
        raise PurchaseOrderError("الأمر بلا بنود.")
    order.status = PurchaseOrderStatus.ISSUED
    order.issued_by_id = user_id
    order.issued_at = datetime.now(timezone.utc)
    db.flush()
    return order


def cancel_purchase_order(
    db: Session, order_id: int, *, user_id: int | None = None
) -> PurchaseOrder:
    order = get_purchase_order(db, order_id)
    if order is None:
        raise PurchaseOrderError("أمر الشراء غير موجود.")
    if order.status == PurchaseOrderStatus.RECEIVED:
        raise PurchaseOrderError("لا يمكن إلغاء أمر مستلم بالكامل.")
    if any(_q(ln.qty_received) > 0 for ln in order.lines):
        raise PurchaseOrderError("يوجد استلام جزئي — لا يُلغى الأمر.")
    order.status = PurchaseOrderStatus.CANCELLED
    db.flush()
    return order


def _refresh_po_status(order: PurchaseOrder) -> None:
    if order.status == PurchaseOrderStatus.CANCELLED:
        return
    if not order.lines:
        return
    any_recv = False
    all_done = True
    for ln in order.lines:
        recv = _q(ln.qty_received)
        ordered = _q(ln.qty_ordered)
        if recv > 0:
            any_recv = True
        if recv + Decimal("0.00005") < ordered:
            all_done = False
    if all_done and any_recv:
        order.status = PurchaseOrderStatus.RECEIVED
    elif any_recv:
        order.status = PurchaseOrderStatus.PARTIAL
    elif order.status == PurchaseOrderStatus.DRAFT:
        pass
    else:
        order.status = PurchaseOrderStatus.ISSUED


def receive_purchase_order(
    db: Session,
    order_id: int,
    *,
    receipts: list[tuple[int, Decimal, Decimal]],
    payment_method_id: int,
    user_id: int | None,
    supplier_invoice_ref: str | None = None,
    note: str | None = None,
    forbid_same_user_as_issuer: bool = True,
) -> Purchase:
    """استلام كميات من أمر صادر — ينشئ فاتورة شراء ويضيف للمخزون، بلا تجاوز للكميات المتبقية."""
    order = get_purchase_order(db, order_id)
    if order is None:
        raise PurchaseOrderError("أمر الشراء غير موجود.")
    if order.status not in (
        PurchaseOrderStatus.ISSUED,
        PurchaseOrderStatus.PARTIAL,
    ):
        raise PurchaseOrderError("الاستلام متاح للأوامر الصادرة أو الجزئية فقط.")
    if (
        forbid_same_user_as_issuer
        and order.issued_by_id
        and user_id
        and int(order.issued_by_id) == int(user_id)
    ):
        raise PurchaseOrderError(
            "فصل المهام: من أصدر أمر الشراء لا يستلم البضاعة بنفسه."
        )

    lines_by_id = {int(ln.id): ln for ln in order.lines}
    inv_lines: list[InventoryPurchaseLineIn] = []
    updates: list[tuple[PurchaseOrderLine, Decimal]] = []
    for line_id, qty_raw, cost_raw in receipts:
        po_line = lines_by_id.get(int(line_id))
        if po_line is None:
            raise PurchaseOrderError("بند أمر شراء غير صالح.")
        qty = _q(qty_raw)
        if qty <= 0:
            continue
        remaining = _q(po_line.qty_ordered) - _q(po_line.qty_received)
        if qty > remaining + Decimal("0.00005"):
            raise PurchaseOrderError(
                f"الكمية المستلمة تتجاوز المتبقي للبند "
                f"(متبقي {remaining})."
            )
        cost = Decimal(str(cost_raw if cost_raw is not None else po_line.unit_cost_est)).quantize(
            MONEY
        )
        if cost < 0:
            raise PurchaseOrderError("سعر الوحدة لا يمكن أن يكون سالباً.")
        inv_lines.append(
            InventoryPurchaseLineIn(
                product_id=int(po_line.product_id),
                quantity=qty,
                unit_cost=cost,
            )
        )
        updates.append((po_line, qty))

    if not inv_lines:
        raise PurchaseOrderError("أدخل كمية مستلمة واحدة على الأقل.")

    try:
        purchase = record_inventory_purchase(
            db,
            payment_method_id=payment_method_id,
            supplier=order.supplier,
            note=(note or f"استلام أمر شراء #{order.id}").strip(),
            lines=inv_lines,
            user_id=user_id,
            warehouse_id=order.warehouse_id,
            supplier_phone=order.supplier_phone,
            supplier_invoice_ref=(supplier_invoice_ref or "").strip() or None,
            po_id=order.id,
        )
    except PaymentsError as e:
        raise PurchaseOrderError(str(e)) from e

    for po_line, qty in updates:
        po_line.qty_received = (_q(po_line.qty_received) + qty).quantize(Q)
    _refresh_po_status(order)
    db.flush()
    return purchase


def open_orders_for_receive(db: Session) -> list[PurchaseOrder]:
    return list_purchase_orders(db, status=None, limit=200)

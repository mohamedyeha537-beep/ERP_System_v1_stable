"""تعديل فواتير شراء المخزون — بنود ورأس الفاتورة ومزامنة المخزون والدفع."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.inventory.models import StockMovementType
from modules.inventory.service import InsufficientStock, apply_movement, get_balance
from modules.payments.cost_reference import is_cost_reference_purchase
from modules.payments.models import PaymentMethod, Purchase, PurchaseKind, PurchaseLine
from modules.payments.service import (
    InventoryPurchaseLineIn,
    PaymentsError,
    assert_purchase_term_payment_method,
    is_supplier_credit_payment_method,
)


class PurchaseEditError(Exception):
    pass


def _load_inventory_purchase(db: Session, purchase_id: int) -> Purchase | None:
    return db.execute(
        select(Purchase)
        .where(Purchase.id == purchase_id, Purchase.kind == PurchaseKind.INVENTORY)
        .options(
            selectinload(Purchase.lines),
            selectinload(Purchase.payments),
            selectinload(Purchase.method),
            selectinload(Purchase.warehouse),
        )
    ).scalar_one_or_none()


def get_editable_inventory_purchase(db: Session, purchase_id: int) -> Purchase:
    purchase = _load_inventory_purchase(db, purchase_id)
    if purchase is None:
        raise PurchaseEditError("فاتورة الشراء غير موجودة.")
    if is_cost_reference_purchase(purchase):
        raise PurchaseEditError(
            "فواتير «مرجع تكلفة» تُعدَّل من صفحة عرض الفاتورة (تكلفة البنود فقط)."
        )
    return purchase


def _validate_inventory_lines(
    db: Session,
    lines: list[InventoryPurchaseLineIn],
) -> tuple[Decimal, list[InventoryPurchaseLineIn]]:
    from modules.catalog.models import Product, ProductKind
    from modules.catalog.service import CatalogError
    from modules.inventory.lots import validate_lot_expiry

    if not lines:
        raise PurchaseEditError("أضف بنداً واحداً على الأقل.")

    pids = [ln.product_id for ln in lines]
    products_by_id = {
        p.id: p
        for p in db.scalars(select(Product).where(Product.id.in_(pids))).all()
    }
    bad_products = [
        products_by_id[pid]
        for pid in pids
        if pid in products_by_id
        and products_by_id[pid].kind == ProductKind.FINAL_SELLABLE
    ]
    if bad_products:
        names = [bp.name_ar for bp in bad_products]
        raise PurchaseEditError(
            "لا يمكن شراء منتجات نهائية في فاتورة المخزون: "
            + "، ".join(names)
            + ". أضف الصنف كـ«مخزني فقط» إن كان يُشترى جاهزاً، أو اشترِ مكوّناته."
        )

    total = Decimal("0")
    cleaned: list[InventoryPurchaseLineIn] = []
    for ln in lines:
        product = products_by_id.get(ln.product_id)
        if product is None:
            raise PurchaseEditError("صنف غير موجود في أحد بنود الفاتورة.")
        if ln.quantity <= 0:
            raise PurchaseEditError("الكمية يجب أن تكون أكبر من صفر.")
        if ln.unit_cost < 0:
            raise PurchaseEditError("سعر الوحدة لا يمكن أن يكون سالباً.")
        try:
            dates = validate_lot_expiry(
                product,
                production_date=ln.production_date,
                expiry_date=ln.expiry_date,
            )
        except CatalogError as exc:
            raise PurchaseEditError(str(exc)) from exc
        if product.expiry_tracked and dates.expiry_date is None:
            raise PurchaseEditError(
                f"تاريخ الانتهاء مطلوب للصنف «{product.name_ar}» — فعّل الصلاحية في كرت الصنف."
            )
        qty = ln.quantity.quantize(Decimal("0.0001"))
        cost = ln.unit_cost.quantize(Decimal("0.001"))
        total += qty * cost
        cleaned.append(
            InventoryPurchaseLineIn(
                product_id=ln.product_id,
                quantity=qty,
                unit_cost=cost,
                production_date=dates.production_date,
                expiry_date=dates.expiry_date,
            )
        )
    total = total.quantize(Decimal("0.001"))
    if total <= 0:
        raise PurchaseEditError("إجمالي الفاتورة يجب أن يكون أكبر من صفر.")
    return total, cleaned


def _qty_by_product_from_purchase_lines(lines: list[PurchaseLine]) -> dict[int, Decimal]:
    out: dict[int, Decimal] = {}
    for ln in lines:
        if ln.product_id is None:
            continue
        pid = int(ln.product_id)
        out[pid] = out.get(pid, Decimal("0")) + Decimal(str(ln.quantity or 0))
    return out


def _qty_by_product_from_input(
    lines: list[InventoryPurchaseLineIn],
) -> dict[int, Decimal]:
    out: dict[int, Decimal] = {}
    for ln in lines:
        out[ln.product_id] = out.get(ln.product_id, Decimal("0")) + ln.quantity
    return out


def _assert_can_reduce_stock(
    db: Session,
    *,
    reductions: dict[int, Decimal],
    warehouse_id: int,
) -> None:
    """يُمنع تقليل الكمية فقط إذا لم يتبقَّ رصيد كافٍ للتراجع (بعد بيع/صرف)."""
    from modules.catalog.models import Product

    for product_id, need in reductions.items():
        if need <= 0:
            continue
        bal = get_balance(db, int(product_id), warehouse_id)
        if bal < need:
            product = db.get(Product, product_id)
            name = product.name_ar if product else str(product_id)
            raise PurchaseEditError(
                f"لا يمكن تقليل كمية «{name}»: الرصيد الحالي ({bal}) أقل من الكمية المراد سحبها ({need}). "
                "يُرجَّح أن جزءاً من الكمية بُيع أو صُرف. "
                "يمكنك إضافة أصناف جديدة أو زيادة الكميات أو تعديل التاريخ/المورد بدون تقليل هذه الكمية."
            )


def _rebuild_purchase_lines_and_lots(
    db: Session,
    purchase: Purchase,
    *,
    lines: list[InventoryPurchaseLineIn],
    warehouse_id: int,
    lot_remaining_by_product: dict[int, Decimal] | None = None,
) -> None:
    """إعادة بناء بنود الفاتورة واللوتات دون تحريك رصيد المخزون.

    lot_remaining_by_product: الكمية المتبقية الفعلية لكل صنف بعد الخصومات السابقة
    (حتى لا تُعاد اللوتات إلى الكمية الأصلية بعد البيع).
    """
    from modules.catalog.models import Product
    from modules.inventory.lots import (
        create_lot_for_purchase_line,
        receipt_batch_no_for_purchase,
        validate_lot_expiry,
        void_lots_for_purchase,
    )

    remaining_map = {
        int(k): Decimal(str(v)).quantize(Decimal("0.0001"))
        for k, v in (lot_remaining_by_product or {}).items()
    }

    void_lots_for_purchase(db, purchase.id)
    for ln in list(purchase.lines):
        db.delete(ln)
    db.flush()

    products_by_id = {
        p.id: p
        for p in db.scalars(
            select(Product).where(Product.id.in_([ln.product_id for ln in lines]))
        ).all()
    }
    if not purchase.receipt_batch_no:
        purchase.receipt_batch_no = receipt_batch_no_for_purchase(purchase.id)
        db.flush()

    # توزيع المتبقي على بنود نفس الصنف بالترتيب
    rem_left = dict(remaining_map)
    line_no = 0
    for ln in lines:
        line_no += 1
        product = products_by_id[ln.product_id]
        line_total = (ln.quantity * ln.unit_cost).quantize(Decimal("0.001"))
        pl = PurchaseLine(
            purchase_id=purchase.id,
            product_id=ln.product_id,
            quantity=ln.quantity,
            unit_cost=ln.unit_cost,
            line_total=line_total,
        )
        db.add(pl)
        db.flush()
        dates = validate_lot_expiry(
            product,
            production_date=ln.production_date,
            expiry_date=ln.expiry_date,
        )
        lot = create_lot_for_purchase_line(
            db,
            purchase=purchase,
            line=pl,
            product=product,
            warehouse_id=warehouse_id,
            line_index=line_no,
            production_date=dates.production_date,
            expiry_date=dates.expiry_date,
            receive_stock=False,
        )
        # الكمية المستلمة = كمية بند الفاتورة؛ المتبقي يحترم المبيعات السابقة + الزيادات الجديدة
        avail = rem_left.get(ln.product_id, Decimal("0"))
        keep = min(ln.quantity, max(Decimal("0"), avail)).quantize(Decimal("0.0001"))
        lot.qty_received = ln.quantity
        lot.qty_remaining = keep
        rem_left[ln.product_id] = (avail - keep).quantize(Decimal("0.0001"))
        db.flush()
    db.flush()


def _purchase_lot_remaining_by_product(db: Session, purchase_id: int) -> dict[int, Decimal]:
    from modules.inventory.models import InventoryLot

    out: dict[int, Decimal] = {}
    for lot in db.scalars(
        select(InventoryLot).where(InventoryLot.purchase_id == purchase_id)
    ).all():
        pid = int(lot.product_id)
        out[pid] = out.get(pid, Decimal("0")) + Decimal(str(lot.qty_remaining or 0))
    return out


def _apply_stock_deltas(
    db: Session,
    purchase: Purchase,
    *,
    old_qty: dict[int, Decimal],
    new_qty: dict[int, Decimal],
    warehouse_id: int,
    user_id: int | None,
) -> None:
    """يطبق فقط فرق الكميات على المخزون (زيادة أو نقصان)."""
    product_ids = set(old_qty) | set(new_qty)
    for pid in product_ids:
        before = old_qty.get(pid, Decimal("0"))
        after = new_qty.get(pid, Decimal("0"))
        delta = (after - before).quantize(Decimal("0.0001"))
        if delta == 0:
            continue
        try:
            apply_movement(
                db,
                product_id=pid,
                quantity_delta=delta,
                movement_type=(
                    StockMovementType.PURCHASE
                    if delta > 0
                    else StockMovementType.ADJUSTMENT
                ),
                user_id=user_id,
                warehouse_id=warehouse_id,
                purchase_id=purchase.id,
                note=(
                    f"تعديل شراء فاتورة #{purchase.id} "
                    + ("زيادة" if delta > 0 else "تخفيض")
                ),
            )
        except InsufficientStock as exc:
            raise PurchaseEditError(str(exc)) from exc


def _assert_can_reverse_stock(
    db: Session,
    *,
    lines: list[PurchaseLine],
    warehouse_id: int,
) -> None:
    """عند تغيير المخزن — يلزم عكس كل الكميات القديمة."""
    merged: dict[int, Decimal] = {}
    for ln in lines:
        if ln.product_id is None:
            continue
        qty = Decimal(str(ln.quantity or 0))
        if qty <= 0:
            continue
        pid = int(ln.product_id)
        merged[pid] = merged.get(pid, Decimal("0")) + qty
    _assert_can_reduce_stock(db, reductions=merged, warehouse_id=warehouse_id)


def _reverse_inventory_lines(
    db: Session,
    purchase: Purchase,
    *,
    warehouse_id: int,
    user_id: int | None,
) -> None:
    from modules.inventory.lots import void_lots_for_purchase

    void_lots_for_purchase(db, purchase.id)
    for ln in list(purchase.lines):
        if ln.product_id is None:
            continue
        try:
            apply_movement(
                db,
                product_id=int(ln.product_id),
                quantity_delta=-Decimal(str(ln.quantity or 0)),
                movement_type=StockMovementType.ADJUSTMENT,
                user_id=user_id,
                warehouse_id=warehouse_id,
                purchase_id=purchase.id,
                note=f"تعديل شراء فاتورة #{purchase.id}",
            )
        except InsufficientStock as exc:
            raise PurchaseEditError(str(exc)) from exc
    for ln in list(purchase.lines):
        db.delete(ln)
    db.flush()


def _apply_inventory_lines(
    db: Session,
    purchase: Purchase,
    *,
    lines: list[InventoryPurchaseLineIn],
    warehouse_id: int,
    user_id: int | None,
) -> None:
    from modules.catalog.models import Product
    from modules.inventory.lots import (
        create_lot_for_purchase_line,
        validate_lot_expiry,
    )

    products_by_id = {
        p.id: p
        for p in db.scalars(
            select(Product).where(Product.id.in_([ln.product_id for ln in lines]))
        ).all()
    }
    if not purchase.receipt_batch_no:
        from modules.inventory.lots import receipt_batch_no_for_purchase

        purchase.receipt_batch_no = receipt_batch_no_for_purchase(purchase.id)
        db.flush()

    line_no = 0
    for ln in lines:
        line_no += 1
        product = products_by_id[ln.product_id]
        line_total = (ln.quantity * ln.unit_cost).quantize(Decimal("0.001"))
        pl = PurchaseLine(
            purchase_id=purchase.id,
            product_id=ln.product_id,
            quantity=ln.quantity,
            unit_cost=ln.unit_cost,
            line_total=line_total,
        )
        db.add(pl)
        db.flush()
        dates = validate_lot_expiry(
            product,
            production_date=ln.production_date,
            expiry_date=ln.expiry_date,
        )
        create_lot_for_purchase_line(
            db,
            purchase=purchase,
            line=pl,
            product=product,
            warehouse_id=warehouse_id,
            line_index=line_no,
            production_date=dates.production_date,
            expiry_date=dates.expiry_date,
        )
        apply_movement(
            db,
            product_id=ln.product_id,
            quantity_delta=ln.quantity,
            movement_type=StockMovementType.PURCHASE,
            user_id=user_id,
            warehouse_id=warehouse_id,
            purchase_id=purchase.id,
            note=f"شراء {purchase.receipt_batch_no} — {pl.lot_code or f'#{purchase.id}'}",
        )
    db.flush()


@dataclass(frozen=True)
class PurchasePaymentSyncResult:
    old_total: Decimal
    new_total: Decimal
    paid_before: Decimal
    paid_after: Decimal
    refunded_total: Decimal
    refund_lines: tuple[tuple[str, Decimal], ...]
    message_ar: str


def _sync_payment_after_edit(
    db: Session,
    purchase: Purchase,
    *,
    old_total: Decimal,
    new_total: Decimal,
    payment_method_id: int,
    pm: PaymentMethod,
) -> PurchasePaymentSyncResult:
    """مزامنة المدفوع مع الإجمالي الجديد.

    - آجل / بلا دفعات: يُحدَّث الإجمالي فقط (ينقص/يزيد المتبقي للمورد).
    - مدفوع جزئياً والمدفوع ≤ الإجمالي الجديد: تبقى الدفعات كما هي.
    - مدفوع (كلياً أو جزئياً) والمدفوع > الإجمالي الجديد: يُعاد الفرق
      إلى نفس محافظ الدفع الأصلية (كاش / مصرف / عهدة) بتخفيض الدفعات من الأقدم.
    - غير آجل: تُوحَّد الدفعات على طريقة السداد المختارة في النموذج.
    """
    payments = list(purchase.payments or [])
    purchase.payment_method_id = payment_method_id
    purchase.amount = new_total
    paid_before = sum(
        (Decimal(str(p.amount or 0)) for p in payments), Decimal("0")
    ).quantize(Decimal("0.001"))
    credit = is_supplier_credit_payment_method(pm)

    if not payments:
        msg = (
            f"حُدِّث الإجمالي إلى {new_total} د.ل — فاتورة آجل بلا دفعات؛ "
            f"المتبقّي للمورد {new_total} د.ل."
            if credit
            else f"حُدِّث الإجمالي إلى {new_total} د.ل — لا دفعات مسجّلة."
        )
        return PurchasePaymentSyncResult(
            old_total=old_total,
            new_total=new_total,
            paid_before=paid_before,
            paid_after=Decimal("0"),
            refunded_total=Decimal("0"),
            refund_lines=(),
            message_ar=msg,
        )

    # المدفوع لا يتجاوز الإجمالي الجديد — أعد الزيادة إلى محافظ الدفع الأصلية
    refund_map: dict[int, Decimal] = {}
    refund_names: dict[int, str] = {}
    if paid_before > new_total:
        excess = (paid_before - new_total).quantize(Decimal("0.001"))
        # الأقدم أولاً: الدفعة الجزئية الأولى غالباً هي الزيادة عند تصحيح الإجمالي
        # (مثال: دُفع 369 ثم 505 بينما الفاتورة الصحيحة 505).
        for pp in sorted(payments, key=lambda p: int(p.id or 0)):
            if excess <= 0:
                break
            amt = Decimal(str(pp.amount or 0)).quantize(Decimal("0.001"))
            if amt <= 0:
                continue
            take = min(amt, excess)
            new_amt = (amt - take).quantize(Decimal("0.001"))
            mid = int(pp.payment_method_id)
            refund_map[mid] = refund_map.get(mid, Decimal("0")) + take
            if mid not in refund_names:
                m = db.get(PaymentMethod, mid)
                refund_names[mid] = (m.name_ar if m else f"#{mid}") or f"#{mid}"
            if new_amt <= 0:
                db.delete(pp)
            else:
                pp.amount = new_amt
            excess = (excess - take).quantize(Decimal("0.001"))
        db.flush()
        db.expire(purchase, ["payments"])
        payments = list(purchase.payments or [])

    reassigned = False
    # غير آجل: وحّد الدفعات على المحفظة المختارة (دفعة واحدة)
    if payments and not credit:
        target_id = int(payment_method_id)
        paid_now = sum(
            (Decimal(str(p.amount or 0)) for p in payments), Decimal("0")
        ).quantize(Decimal("0.001"))
        needs_merge = len(payments) > 1 or any(
            int(p.payment_method_id) != target_id for p in payments
        )
        if needs_merge and paid_now > 0:
            keep = sorted(payments, key=lambda p: int(p.id or 0))[0]
            for pp in payments:
                if int(pp.id or 0) != int(keep.id or 0):
                    db.delete(pp)
            keep.payment_method_id = target_id
            keep.amount = paid_now
            db.flush()
            db.expire(purchase, ["payments"])
            payments = list(purchase.payments or [])
            reassigned = True

    paid_after = sum(
        (Decimal(str(p.amount or 0)) for p in payments), Decimal("0")
    ).quantize(Decimal("0.001"))
    if paid_after > new_total:
        raise PurchaseEditError("مجموع الدفعات يتجاوز الإجمالي الجديد بعد التعديل.")

    refunded_total = sum(refund_map.values(), Decimal("0")).quantize(Decimal("0.001"))
    refund_lines = tuple(
        (refund_names[mid], amt.quantize(Decimal("0.001")))
        for mid, amt in sorted(refund_map.items())
        if amt > 0
    )
    outstanding = (new_total - paid_after).quantize(Decimal("0.001"))
    method_label = (pm.name_ar or "").strip() or f"#{payment_method_id}"

    if refunded_total > 0:
        parts = "، ".join(f"{name} (+{amt} د.ل)" for name, amt in refund_lines)
        msg = (
            f"خُفِّض الإجمالي من {old_total} إلى {new_total} د.ل — "
            f"أُعيد {refunded_total} د.ل إلى: {parts}."
        )
        if outstanding > 0:
            msg += f" المتبقّي على الفاتورة {outstanding} د.ل."
        if reassigned:
            msg += f" وُحِّدت الدفعات على: {method_label}."
    elif reassigned:
        msg = (
            f"حُدِّث الإجمالي إلى {new_total} د.ل — "
            f"وُحِّد المدفوع {paid_after} د.ل على: {method_label}."
        )
        if outstanding > 0:
            msg += f" المتبقّي {outstanding} د.ل."
    elif paid_after <= 0:
        msg = (
            f"حُدِّث الإجمالي إلى {new_total} د.ل — بلا مدفوع؛ "
            f"المتبقّي للمورد {new_total} د.ل."
        )
    elif outstanding > 0:
        msg = (
            f"حُدِّث الإجمالي إلى {new_total} د.ل — المدفوع {paid_after} د.ل "
            f"كما هو؛ المتبقّي {outstanding} د.ل."
        )
    else:
        msg = (
            f"حُدِّث الإجمالي إلى {new_total} د.ل — الفاتورة مسدّدة بالكامل "
            f"({paid_after} د.ل)."
        )

    return PurchasePaymentSyncResult(
        old_total=old_total,
        new_total=new_total,
        paid_before=paid_before,
        paid_after=paid_after,
        refunded_total=refunded_total,
        refund_lines=refund_lines,
        message_ar=msg,
    )


def _repost_purchase_gl_after_edit(
    db: Session,
    purchase: Purchase,
    *,
    pm: PaymentMethod,
    user_id: int | None,
    prior_payment_ids: list[int] | None = None,
) -> None:
    """عكس قيود الشراء/السداد القديمة وإعادة ترحيلها بالمبالغ الجديدة."""
    from modules.gl.posting import (
        post_inventory_purchase_shadow_safe,
        post_purchase_payment_shadow_safe,
    )
    from modules.gl.reversal import reverse_by_idempotency_key

    reverse_by_idempotency_key(
        db,
        f"purchase:inventory:{purchase.id}",
        description_suffix=" — تعديل فاتورة شراء",
        created_by_id=user_id,
        ignore_cutover=True,
    )
    payments = list(purchase.payments or [])
    reverse_ids = {
        int(pid)
        for pid in (prior_payment_ids or [])
        if pid is not None
    }
    reverse_ids.update(int(pp.id) for pp in payments if pp.id is not None)
    for pid in sorted(reverse_ids):
        reverse_by_idempotency_key(
            db,
            f"purchase_payment:{pid}",
            description_suffix=" — تعديل فاتورة شراء",
            created_by_id=user_id,
            ignore_cutover=True,
        )

    post_inventory_purchase_shadow_safe(db, purchase)
    if is_supplier_credit_payment_method(pm):
        return
    for pp in payments:
        post_purchase_payment_shadow_safe(db, pp)


def edit_inventory_purchase(
    db: Session,
    *,
    purchase_id: int,
    payment_method_id: int,
    supplier: str | None,
    supplier_phone: str | None,
    note: str | None,
    lines: list[InventoryPurchaseLineIn],
    warehouse_id: int,
    user_id: int | None,
    created_at: datetime | None = None,
    supplier_invoice_ref: str | None = None,
    invoice_image_filename: str | None = None,
    remove_invoice_image: bool = False,
) -> tuple[Purchase, PurchasePaymentSyncResult]:
    from modules.inventory.service import WarehouseError, get_main_warehouse, resolve_warehouse_id

    purchase = get_editable_inventory_purchase(db, purchase_id)
    old_total = Decimal(str(purchase.amount or 0)).quantize(Decimal("0.001"))
    old_wid = purchase.warehouse_id
    old_lines = list(purchase.lines)
    old_qty = _qty_by_product_from_purchase_lines(old_lines)
    prior_payment_ids = [
        int(pp.id) for pp in (purchase.payments or []) if pp.id is not None
    ]

    try:
        pm = assert_purchase_term_payment_method(db, payment_method_id)
    except PaymentsError as exc:
        raise PurchaseEditError(str(exc)) from exc

    try:
        new_wid = resolve_warehouse_id(db, warehouse_id)
    except WarehouseError as exc:
        raise PurchaseEditError(str(exc)) from exc

    new_total, cleaned = _validate_inventory_lines(db, lines)
    new_qty = _qty_by_product_from_input(cleaned)

    reverse_wid = int(old_wid) if old_wid is not None else get_main_warehouse(db).id
    warehouse_changed = int(new_wid) != int(reverse_wid)

    purchase.supplier = (supplier or "").strip() or None
    purchase.supplier_phone = (supplier_phone or "").strip() or None
    purchase.note = (note or "").strip() or None
    purchase.supplier_invoice_ref = (supplier_invoice_ref or "").strip() or None
    purchase.warehouse_id = new_wid
    if created_at is not None:
        purchase.created_at = created_at
    if remove_invoice_image:
        purchase.invoice_image_filename = None
    elif invoice_image_filename:
        purchase.invoice_image_filename = invoice_image_filename

    from modules.payments.purchase_integrity import (
        assert_invoice_image_required,
        assert_unique_supplier_invoice_ref,
    )

    try:
        assert_unique_supplier_invoice_ref(
            db,
            supplier=purchase.supplier,
            supplier_invoice_ref=purchase.supplier_invoice_ref,
            exclude_purchase_id=int(purchase.id),
        )
        assert_invoice_image_required(
            db,
            amount=Decimal(str(new_total)),
            invoice_image_filename=purchase.invoice_image_filename,
        )
    except PaymentsError as exc:
        raise PurchaseEditError(str(exc)) from exc

    if warehouse_changed:
        # نقل بين مخازن: عكس القديم كاملاً ثم إدخال الجديد في المخزن الجديد.
        _assert_can_reverse_stock(db, lines=old_lines, warehouse_id=reverse_wid)
        _reverse_inventory_lines(
            db, purchase, warehouse_id=reverse_wid, user_id=user_id
        )
        _apply_inventory_lines(
            db,
            purchase,
            lines=cleaned,
            warehouse_id=new_wid,
            user_id=user_id,
        )
    else:
        # نفس المخزن: حرّك المخزون بالفرق فقط — إضافة منتج/زيادة كمية/تعديل تاريخ لا تتأثر إن لم تُخفَّض كمية.
        reductions = {
            pid: (old_qty[pid] - new_qty.get(pid, Decimal("0"))).quantize(
                Decimal("0.0001")
            )
            for pid in old_qty
            if old_qty[pid] > new_qty.get(pid, Decimal("0"))
        }
        _assert_can_reduce_stock(
            db, reductions=reductions, warehouse_id=reverse_wid
        )
        # المتبقي قبل إعادة البناء + الزيادات الجديدة
        lot_rem = _purchase_lot_remaining_by_product(db, purchase.id)
        for pid, after in new_qty.items():
            before = old_qty.get(pid, Decimal("0"))
            delta = (after - before).quantize(Decimal("0.0001"))
            if delta > 0:
                lot_rem[pid] = lot_rem.get(pid, Decimal("0")) + delta
        _rebuild_purchase_lines_and_lots(
            db,
            purchase,
            lines=cleaned,
            warehouse_id=new_wid,
            lot_remaining_by_product=lot_rem,
        )
        _apply_stock_deltas(
            db,
            purchase,
            old_qty=old_qty,
            new_qty=new_qty,
            warehouse_id=new_wid,
            user_id=user_id,
        )

    sync = _sync_payment_after_edit(
        db,
        purchase,
        old_total=old_total,
        new_total=new_total,
        payment_method_id=payment_method_id,
        pm=pm,
    )

    # ثبّت الإجمالي/الدفعات ثم أعد تحميل علاقة الدفعات قبل إعادة ترحيل GL
    db.flush()
    db.expire(purchase, ["payments"])
    _repost_purchase_gl_after_edit(
        db,
        purchase,
        pm=pm,
        user_id=user_id,
        prior_payment_ids=prior_payment_ids,
    )
    return purchase, sync

"""مصروفات وردية الفندق."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from modules.hotel.shift_models import HotelShift, HotelShiftError, HotelShiftStatus
from modules.payments.models import PaymentMethod, PaymentMethodKind, Purchase, PurchaseKind
from modules.payments.service import PaymentsError, record_expense
from modules.platform.business_domain import BusinessDomain


def _known_expense_labels(db: Session) -> list[str]:
    from modules.pos_shifts.expense_categories import known_expense_labels

    return known_expense_labels(db)


def _shift_expense_scope(db: Session, shift_id: int):
    direct = Purchase.hotel_shift_id == shift_id
    sh = db.get(HotelShift, shift_id)
    if sh is None:
        return direct
    labels = _known_expense_labels(db)
    # استرداد محفظة من درج الاستقبال — حتى لو نُسي hotel_shift_id
    wallet_refund = Purchase.expense_category.like("استرداد محفظة%")
    fallback = [
        Purchase.hotel_shift_id.is_(None),
        or_(
            Purchase.created_by_id == sh.user_id,
            wallet_refund,
        ),
        or_(
            Purchase.expense_category.like("مصروف وردية%"),
            Purchase.expense_category.in_(labels) if labels else False,
            wallet_refund,
        ),
    ]
    if sh.opened_at is not None:
        fallback.append(Purchase.created_at >= sh.opened_at)
    fallback.append(Purchase.created_at <= (sh.closed_at or datetime.now(timezone.utc)))

    # أي مصروف على محفظة استقبال الفندق أثناء نافذة الجلسة
    reception_ids: list[int] = []
    try:
        from modules.payments.service import ensure_hotel_reception_payment_methods

        recv = ensure_hotel_reception_payment_methods(db)
        reception_ids = [int(recv["CASH"].id), int(recv["BANK"].id)]
    except Exception:  # noqa: BLE001
        reception_ids = []
    reception_clause = None
    if reception_ids and sh.opened_at is not None:
        reception_clause = and_(
            Purchase.hotel_shift_id.is_(None),
            Purchase.payment_method_id.in_(reception_ids),
            Purchase.created_at >= sh.opened_at,
            Purchase.created_at <= (sh.closed_at or datetime.now(timezone.utc)),
            or_(
                Purchase.business_domain == "hotel",
                Purchase.business_domain == "HOTEL",
                wallet_refund,
            ),
        )

    parts = [direct, and_(*fallback)]
    if reception_clause is not None:
        parts.append(reception_clause)
    return or_(*parts)


def sum_shift_expenses(db: Session, shift_id: int) -> Decimal:
    raw = db.scalar(
        select(func.coalesce(func.sum(Purchase.amount), 0)).where(
            _shift_expense_scope(db, shift_id),
            Purchase.kind == PurchaseKind.EXPENSE,
        )
    )
    return Decimal(str(raw or 0)).quantize(Decimal("0.001"))


def _sum_shift_expenses_by_kind(
    db: Session, shift_id: int, *, cash: bool
) -> Decimal:
    """مصروفات الوردية حسب وسيلة الدفع (كاش أو غير كاش)."""
    rows = list(
        db.scalars(
            select(Purchase)
            .options(joinedload(Purchase.method))
            .where(
                _shift_expense_scope(db, shift_id),
                Purchase.kind == PurchaseKind.EXPENSE,
            )
        )
        .unique()
        .all()
    )
    total = Decimal("0")
    for p in rows:
        kind = getattr(getattr(p, "method", None), "kind", None)
        is_cash = kind == PaymentMethodKind.CASH or (
            kind is not None and str(getattr(kind, "value", kind)).upper() == "CASH"
        )
        if cash and is_cash:
            total += Decimal(str(p.amount or 0))
        elif not cash and not is_cash:
            total += Decimal(str(p.amount or 0))
    return total.quantize(Decimal("0.001"))


def sum_hotel_shift_cash_expenses(db: Session, shift_id: int) -> Decimal:
    return _sum_shift_expenses_by_kind(db, shift_id, cash=True)


def sum_hotel_shift_bank_expenses(db: Session, shift_id: int) -> Decimal:
    return _sum_shift_expenses_by_kind(db, shift_id, cash=False)


def list_shift_expenses(db: Session, shift_id: int, *, limit: int = 50) -> list[Purchase]:
    return list(
        db.scalars(
            select(Purchase)
            .options(joinedload(Purchase.method))
            .where(
                _shift_expense_scope(db, shift_id),
                Purchase.kind == PurchaseKind.EXPENSE,
            )
            .order_by(Purchase.id.desc())
            .limit(limit)
        )
        .unique()
        .all()
    )


def is_wallet_refund_expense(purchase: Purchase | None) -> bool:
    """صرف استرداد محفظة عميل (ليس مصروفاً تشغيلياً عاماً)."""
    if purchase is None:
        return False
    cat = (getattr(purchase, "expense_category", None) or "").strip()
    note = (getattr(purchase, "note", None) or "").strip()
    return cat.startswith("استرداد محفظة") or "استرداد محفظة" in note


def expense_display_label(purchase: Purchase) -> str:
    """عنوان واضح للعرض: استرداد لشخص معيّن أو بند المصروف."""
    if is_wallet_refund_expense(purchase):
        who = (getattr(purchase, "supplier", None) or "").strip()
        if who:
            return f"استرداد محفظة — {who}"
        return "استرداد محفظة نزيل"
    cat = (getattr(purchase, "expense_category", None) or "").strip()
    return cat or "مصروف تشغيلي"


def classify_shift_expenses(
    expenses: list[Purchase],
) -> tuple[list[Purchase], list[Purchase], Decimal, Decimal, Decimal, Decimal]:
    """يفصل استرداد المحفظة عن مصروف التشغيل + مجاميع كاش/مصرف.

    يعيد:
      wallet_refunds, operating_expenses,
      refund_cash, refund_bank, operating_cash, operating_bank
    """
    refunds: list[Purchase] = []
    operating: list[Purchase] = []
    ref_c = ref_b = op_c = op_b = Decimal("0")
    for p in expenses:
        amt = Decimal(str(p.amount or 0)).quantize(Decimal("0.001"))
        kind = getattr(getattr(p, "method", None), "kind", None)
        is_cash = kind == PaymentMethodKind.CASH or (
            kind is not None and str(getattr(kind, "value", kind)).upper() == "CASH"
        )
        if is_wallet_refund_expense(p):
            refunds.append(p)
            if is_cash:
                ref_c += amt
            else:
                ref_b += amt
        else:
            operating.append(p)
            if is_cash:
                op_c += amt
            else:
                op_b += amt
    return (
        refunds,
        operating,
        ref_c.quantize(Decimal("0.001")),
        ref_b.quantize(Decimal("0.001")),
        op_c.quantize(Decimal("0.001")),
        op_b.quantize(Decimal("0.001")),
    )


def _resolve_category_key(db: Session, raw: str) -> str:
    from modules.pos_shifts.expense_categories import load_shift_expense_categories

    raw = (raw or "").strip()
    if not raw:
        raise HotelShiftError("اختر بند المصروف.")
    items = load_shift_expense_categories(db)
    for c in items:
        if c.get("key") == raw or c.get("label") == raw:
            if not c.get("active", True):
                raise HotelShiftError("هذا البند معطّل — راجع بنود المصروف من الإدارة.")
            return str(c["key"])
    leftover = raw
    if leftover.startswith("مصروف وردية"):
        leftover = leftover.split("—", 1)[-1].strip()
    for c in items:
        if c.get("label") == leftover and c.get("active", True):
            return str(c["key"])
    raise HotelShiftError("بند المصروف غير معروف — أضف البند من صفحة بنود مصروف الجلسة.")


def hotel_shift_expense_employees(db: Session) -> list[dict]:
    """موظفون نشطون لاختيار المستفيد من السلفة (فندق + مشترك)."""
    from modules.hr.models import Employee, EmployeeStatus

    rows = list(
        db.scalars(
            select(Employee)
            .where(
                Employee.status == EmployeeStatus.ACTIVE,
                Employee.business_domain.in_(
                    (
                        BusinessDomain.HOTEL.value,
                        BusinessDomain.SHARED.value,
                    )
                ),
            )
            .order_by(Employee.full_name_ar)
        ).all()
    )
    if not rows:
        from modules.hr.service import list_employees

        rows = list_employees(db, only_active=True)
    return [
        {"id": int(e.id), "name": (e.full_name_ar or "").strip() or f"موظف #{e.id}"}
        for e in rows
    ]


def hotel_shift_expense_ui_context(db: Session) -> dict:
    from modules.pos_shifts.expense_categories import (
        active_categories_for_pos,
        advance_category_keys,
        ensure_category_gl_maps,
    )

    ensure_category_gl_maps(db)
    cats = active_categories_for_pos(db)
    return {
        "shift_expense_categories": cats,
        "shift_expense_advance_keys": advance_category_keys(db),
        "shift_expense_employees": hotel_shift_expense_employees(db),
    }


def record_hotel_shift_expense(
    db: Session,
    *,
    shift_id: int,
    amount: Decimal,
    payment_method_id: int,
    category: str,
    note: str | None,
    user_id: int | None,
    employee_id: int | None = None,
) -> Purchase:
    from modules.pos_shifts.expense_categories import (
        category_expense_label,
        ensure_category_gl_maps,
        is_advance_category,
    )

    shift = db.get(HotelShift, shift_id)
    if shift is None or shift.status != HotelShiftStatus.OPEN:
        raise HotelShiftError("لا توجد وردية مفتوحة.")
    ensure_category_gl_maps(db)
    category_key = _resolve_category_key(db, category)
    note_txt = (note or "").strip() or None

    if is_advance_category(db, category_key):
        if not employee_id or int(employee_id) <= 0:
            raise HotelShiftError("اختر الموظف المستفيد من السلفة.")
        try:
            from modules.hr.service import HRError, grant_advance

            adv = grant_advance(
                db,
                employee_id=int(employee_id),
                amount=amount,
                payment_method_id=payment_method_id,
                record_as_expense=True,
                notes=note_txt or None,
                given_by_id=user_id,
                hotel_shift_id=shift_id,
                business_domain=BusinessDomain.HOTEL.value,
                allow_any_pay_wallet=True,
            )
        except HRError as exc:
            raise HotelShiftError(str(exc)) from exc
        purchase = db.get(Purchase, adv.purchase_id) if adv.purchase_id else None
        if purchase is None:
            raise HotelShiftError("تعذّر ربط السلفة بقيد الصرف.")
        return purchase

    label = category_expense_label(db, category_key)
    try:
        purchase = record_expense(
            db,
            amount=amount,
            payment_method_id=payment_method_id,
            expense_category=label,
            supplier=None,
            note=note_txt,
            user_id=user_id,
            business_domain=BusinessDomain.HOTEL.value,
            allow_any_pay_wallet=True,
        )
    except PaymentsError as exc:
        raise HotelShiftError(str(exc)) from exc
    purchase.hotel_shift_id = shift_id
    db.flush()
    return purchase


def list_hotel_expense_methods(db: Session) -> list[PaymentMethod]:
    from modules.payments.service import ensure_hotel_reception_payment_methods

    wallets = ensure_hotel_reception_payment_methods(db)
    return [wallets["CASH"], wallets["BANK"]]

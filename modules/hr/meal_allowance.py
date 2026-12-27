from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.hr.models import (
    Employee,
    EmployeeMealRedemption,
    EmployeeMealWallet,
    EmployeeStatus,
)


class EmployeeMealError(Exception):
    pass


STAFF_MEAL_PAYMENT_METHOD_NAME = "بدل وجبات الموظفين"
STAFF_MEAL_EXPENSE_CATEGORY = "وجبات موظفين"
STAFF_MEAL_EXPENSE_REF_PREFIX = "employee-meal-sale-"


def current_period_label(today: date | None = None) -> str:
    d = today or date.today()
    return f"{d.year:04d}-{d.month:02d}"


def parse_money(raw: str | Decimal | int | float | None) -> Decimal:
    try:
        val = Decimal(str(raw or "0").strip() or "0").quantize(Decimal("0.001"))
    except (InvalidOperation, ValueError):
        raise EmployeeMealError("قيمة بدل الوجبات غير صالحة.") from None
    if val < 0:
        raise EmployeeMealError("لا يمكن إدخال قيمة سالبة.")
    return val


def active_employees(db: Session) -> list[Employee]:
    return list(
        db.scalars(
            select(Employee)
            .where(Employee.status == EmployeeStatus.ACTIVE)
            .order_by(Employee.full_name_ar)
        ).all()
    )


def ensure_meal_wallet(
    db: Session,
    *,
    employee_id: int,
    period_label: str,
    allowance_amount: Decimal,
    notes: str = "",
    is_active: bool = True,
) -> EmployeeMealWallet:
    emp = db.get(Employee, employee_id)
    if emp is None or emp.status != EmployeeStatus.ACTIVE:
        raise EmployeeMealError("الموظف غير موجود أو غير نشط.")
    period = (period_label or "").strip()
    if len(period) != 7 or period[4] != "-":
        raise EmployeeMealError("الفترة يجب أن تكون بصيغة YYYY-MM.")
    row = db.scalar(
        select(EmployeeMealWallet).where(
            EmployeeMealWallet.employee_id == employee_id,
            EmployeeMealWallet.period_label == period,
        )
    )
    if row is None:
        row = EmployeeMealWallet(employee_id=employee_id, period_label=period)
        db.add(row)
    row.allowance_amount = allowance_amount
    row.notes = (notes or "").strip() or None
    row.is_active = is_active
    db.flush()
    return row


def wallet_spent(db: Session, wallet_id: int) -> Decimal:
    total = db.scalar(
        select(func.coalesce(func.sum(EmployeeMealRedemption.covered_amount), 0)).where(
            EmployeeMealRedemption.wallet_id == wallet_id
        )
    )
    return Decimal(str(total or 0)).quantize(Decimal("0.001"))


def wallet_balance(db: Session, wallet: EmployeeMealWallet) -> Decimal:
    return (Decimal(str(wallet.allowance_amount or 0)) - wallet_spent(db, wallet.id)).quantize(
        Decimal("0.001")
    )


def get_employee_wallet(
    db: Session, employee_id: int, period_label: str | None = None
) -> EmployeeMealWallet | None:
    period = period_label or current_period_label()
    return db.scalar(
        select(EmployeeMealWallet).where(
            EmployeeMealWallet.employee_id == employee_id,
            EmployeeMealWallet.period_label == period,
            EmployeeMealWallet.is_active.is_(True),
        )
    )


@dataclass(frozen=True)
class EmployeeMealCheckoutOption:
    employee: Employee
    wallet: EmployeeMealWallet | None
    allowance: Decimal
    spent: Decimal
    balance: Decimal


def checkout_employee_options(
    db: Session, period_label: str | None = None
) -> list[EmployeeMealCheckoutOption]:
    period = period_label or current_period_label()
    out: list[EmployeeMealCheckoutOption] = []
    for emp in active_employees(db):
        wallet = get_employee_wallet(db, emp.id, period)
        allowance = Decimal(str(wallet.allowance_amount or 0)).quantize(Decimal("0.001")) if wallet else Decimal("0")
        spent = wallet_spent(db, wallet.id) if wallet else Decimal("0")
        balance = (allowance - spent).quantize(Decimal("0.001"))
        out.append(
            EmployeeMealCheckoutOption(
                employee=emp,
                wallet=wallet,
                allowance=allowance,
                spent=spent,
                balance=balance,
            )
        )
    return out


def _ensure_period_wallet(db: Session, employee_id: int) -> EmployeeMealWallet:
    """محفظة الشهر الحالي — تُنشأ برصيد 0 إن لزم لوسم وجبة شخصية."""
    period = current_period_label()
    wallet = get_employee_wallet(db, employee_id, period)
    if wallet is not None:
        return wallet
    return ensure_meal_wallet(
        db,
        employee_id=employee_id,
        period_label=period,
        allowance_amount=Decimal("0"),
        is_active=True,
    )


def record_employee_meal_for_sale(
    db: Session,
    *,
    employee_id: int,
    sale_id: int,
    sale_total: Decimal,
    covered_amount: Decimal,
    personal_amount: Decimal,
    created_by_id: int | None,
    note: str = "",
) -> EmployeeMealRedemption:
    """يسجّل وجبة موظف على الفاتورة (حتى لو التغطية 0 = دفع شخصي كامل)."""
    total = Decimal(str(sale_total or 0)).quantize(Decimal("0.001"))
    cover = max(Decimal(str(covered_amount or 0)), Decimal("0")).quantize(Decimal("0.001"))
    personal = max(Decimal(str(personal_amount or 0)), Decimal("0")).quantize(Decimal("0.001"))
    if total < 0:
        total = Decimal("0")
    existing = db.scalar(
        select(EmployeeMealRedemption).where(EmployeeMealRedemption.sale_id == sale_id)
    )
    if existing is not None:
        raise EmployeeMealError("تم تسجيل وجبة موظف لهذه الفاتورة مسبقاً.")
    wallet = _ensure_period_wallet(db, employee_id)
    row = EmployeeMealRedemption(
        wallet_id=wallet.id,
        employee_id=employee_id,
        sale_id=sale_id,
        sale_total=total,
        covered_amount=cover,
        personal_amount=personal,
        created_by_id=created_by_id,
        note=(note or "").strip()
        or (
            f"استهلاك وجبة من رصيد {wallet.period_label}"
            if cover > 0
            else f"وجبة موظف — دفع شخصي ({wallet.period_label})"
        ),
    )
    db.add(row)
    db.flush()
    return row


def consume_wallet_for_sale(
    db: Session,
    *,
    employee_id: int,
    sale_id: int,
    sale_total: Decimal,
    requested_cover: Decimal,
    created_by_id: int | None,
) -> tuple[EmployeeMealRedemption, Decimal, Decimal]:
    """Returns (redemption, covered_amount, personal_amount). دائماً يسجّل الاستهلاك."""
    total = Decimal(str(sale_total or 0)).quantize(Decimal("0.001"))
    if total < 0:
        total = Decimal("0")
    wallet = get_employee_wallet(db, employee_id)
    if wallet is None:
        raise EmployeeMealError("لا يوجد رصيد وجبات نشط لهذا الموظف في الشهر الحالي.")
    available = wallet_balance(db, wallet)
    cover = min(total, available, Decimal(str(requested_cover or total))).quantize(
        Decimal("0.001")
    )
    if cover < 0:
        cover = Decimal("0")
    personal = (total - cover).quantize(Decimal("0.001"))
    row = record_employee_meal_for_sale(
        db,
        employee_id=employee_id,
        sale_id=sale_id,
        sale_total=total,
        covered_amount=cover,
        personal_amount=personal,
        created_by_id=created_by_id,
        note=f"استهلاك وجبة من رصيد {wallet.period_label}",
    )
    return row, cover, personal


def reverse_employee_meal_for_sale(db: Session, sale_id: int) -> bool:
    """يعكس استهلاك المحفظة ومصروف الاستحقاق المرتبط بالفاتورة."""
    row = db.scalar(
        select(EmployeeMealRedemption).where(EmployeeMealRedemption.sale_id == int(sale_id))
    )
    if row is None:
        return False
    covered = Decimal(str(row.covered_amount or 0)).quantize(Decimal("0.001"))
    from modules.payments.models import Purchase, PurchaseKind

    ref = employee_meal_expense_ref(int(sale_id))
    expense = db.scalar(
        select(Purchase).where(
            Purchase.kind == PurchaseKind.EXPENSE,
            Purchase.supplier_invoice_ref == ref,
        )
    )
    if expense is not None:
        db.delete(expense)
    db.delete(row)
    db.flush()
    # إن بقي مصروف بقيمة مغطاة بعد حذف صف الاستهلاك — لا شيء؛ الحذف كافٍ
    _ = covered
    return True


def adjust_employee_meal_for_refund(
    db: Session, sale_id: int, *, refund_total: Decimal
) -> bool:
    """يخفض تسجيل الوجبة بنسبة المرتجع؛ يعكس بالكامل إذا صافي الفاتورة صفر."""
    row = db.scalar(
        select(EmployeeMealRedemption).where(EmployeeMealRedemption.sale_id == int(sale_id))
    )
    if row is None:
        return False
    refund = max(Decimal(str(refund_total or 0)), Decimal("0")).quantize(Decimal("0.001"))
    if refund <= 0:
        return False
    sale_total = Decimal(str(row.sale_total or 0)).quantize(Decimal("0.001"))
    new_total = (sale_total - refund).quantize(Decimal("0.001"))
    if new_total <= 0:
        return reverse_employee_meal_for_sale(db, sale_id)

    covered = Decimal(str(row.covered_amount or 0)).quantize(Decimal("0.001"))
    personal = Decimal(str(row.personal_amount or 0)).quantize(Decimal("0.001"))
    reduce_cover = min(covered, refund)
    covered = (covered - reduce_cover).quantize(Decimal("0.001"))
    rem = (refund - reduce_cover).quantize(Decimal("0.001"))
    personal = max(personal - rem, Decimal("0")).quantize(Decimal("0.001"))
    row.sale_total = new_total
    row.covered_amount = covered
    row.personal_amount = personal
    db.flush()

    from modules.hr.models import Employee

    emp = db.get(Employee, int(row.employee_id))
    if emp is not None:
        if covered > 0:
            ensure_employee_meal_expense_for_sale(
                db,
                employee=emp,
                sale_id=int(sale_id),
                covered_amount=covered,
                user_id=row.created_by_id,
            )
        else:
            from modules.payments.models import Purchase, PurchaseKind

            ref = employee_meal_expense_ref(int(sale_id))
            expense = db.scalar(
                select(Purchase).where(
                    Purchase.kind == PurchaseKind.EXPENSE,
                    Purchase.supplier_invoice_ref == ref,
                )
            )
            if expense is not None:
                db.delete(expense)
                db.flush()
    return True


@dataclass(frozen=True)
class EmployeeMealPeriodReport:
    period_label: str
    employee_id: int | None
    wallet_allowance_total: Decimal
    wallet_spent_total: Decimal
    covered_total: Decimal
    personal_total: Decimal
    sale_count: int
    redemptions: list[EmployeeMealRedemption]


def period_meal_report(
    db: Session,
    *,
    period_label: str | None = None,
    employee_id: int | None = None,
) -> EmployeeMealPeriodReport:
    period = (period_label or "").strip() or current_period_label()
    wallets_q = select(EmployeeMealWallet).where(
        EmployeeMealWallet.period_label == period
    )
    if employee_id is not None:
        wallets_q = wallets_q.where(EmployeeMealWallet.employee_id == int(employee_id))
    wallets = list(db.scalars(wallets_q).all())
    allowance_total = sum(
        (Decimal(str(w.allowance_amount or 0)) for w in wallets), Decimal("0")
    ).quantize(Decimal("0.001"))
    spent_total = sum(
        (wallet_spent(db, w.id) for w in wallets), Decimal("0")
    ).quantize(Decimal("0.001"))

    red_q = (
        select(EmployeeMealRedemption)
        .join(EmployeeMealWallet, EmployeeMealRedemption.wallet_id == EmployeeMealWallet.id)
        .where(EmployeeMealWallet.period_label == period)
        .order_by(EmployeeMealRedemption.id.desc())
    )
    if employee_id is not None:
        red_q = red_q.where(EmployeeMealRedemption.employee_id == int(employee_id))
    redemptions = list(db.scalars(red_q).all())
    covered = sum(
        (Decimal(str(r.covered_amount or 0)) for r in redemptions), Decimal("0")
    ).quantize(Decimal("0.001"))
    personal = sum(
        (Decimal(str(r.personal_amount or 0)) for r in redemptions), Decimal("0")
    ).quantize(Decimal("0.001"))
    return EmployeeMealPeriodReport(
        period_label=period,
        employee_id=employee_id,
        wallet_allowance_total=allowance_total,
        wallet_spent_total=spent_total,
        covered_total=covered,
        personal_total=personal,
        sale_count=len(redemptions),
        redemptions=redemptions,
    )


def ensure_staff_meal_payment_method(db: Session):
    from modules.payments.models import PaymentMethod, PaymentMethodDomain, PaymentMethodKind

    row = db.scalar(
        select(PaymentMethod).where(PaymentMethod.name_ar == STAFF_MEAL_PAYMENT_METHOD_NAME)
    )
    if row is None:
        row = PaymentMethod(
            name_ar=STAFF_MEAL_PAYMENT_METHOD_NAME,
            kind=PaymentMethodKind.OTHER,
            is_active=True,
            sort_order=850,
            can_receive=True,
            can_pay=False,
            can_fund=False,
            is_system=True,
            show_on_dashboard=False,
            business_domain=PaymentMethodDomain.RESTAURANT,
        )
        db.add(row)
    row.kind = PaymentMethodKind.OTHER
    row.is_active = True
    row.can_receive = True
    row.can_pay = False
    row.can_fund = False
    row.is_system = True
    row.show_on_dashboard = False
    row.business_domain = PaymentMethodDomain.RESTAURANT
    db.flush()
    return row


def employee_meal_expense_ref(sale_id: int) -> str:
    return f"{STAFF_MEAL_EXPENSE_REF_PREFIX}{sale_id}"


def ensure_employee_meal_expense_for_sale(
    db: Session,
    *,
    employee: Employee,
    sale_id: int,
    covered_amount: Decimal,
    user_id: int | None,
):
    """يسجّل الجزء الذي تحمله المطعم كمصروف تشغيل بدون خصم خزينة."""
    amt = max(Decimal(str(covered_amount or 0)), Decimal("0")).quantize(Decimal("0.001"))
    if amt <= 0:
        return None
    from modules.payments.models import Purchase, PurchaseKind
    from modules.payments.service import record_accrual_expense
    from modules.gl.posting import post_expense_shadow_safe

    ref = employee_meal_expense_ref(sale_id)
    existing = db.scalar(
        select(Purchase).where(
            Purchase.kind == PurchaseKind.EXPENSE,
            Purchase.supplier_invoice_ref == ref,
        )
    )
    if existing is not None:
        if Decimal(str(existing.amount or 0)).quantize(Decimal("0.001")) != amt:
            existing.amount = amt
            existing.note = (
                f"وجبة موظف #{employee.id} — {employee.full_name_ar} — فاتورة بيع #{sale_id} "
                "(استحقاق داخلي بدون خصم من الخزينة)"
            )
        post_expense_shadow_safe(db, existing)
        return existing
    purchase = record_accrual_expense(
        db,
        amount=amt,
        expense_category=STAFF_MEAL_EXPENSE_CATEGORY,
        supplier=employee.full_name_ar,
        note=(
            f"وجبة موظف #{employee.id} — {employee.full_name_ar} — فاتورة بيع #{sale_id} "
            "(استحقاق داخلي بدون خصم من الخزينة)"
        ),
        user_id=user_id,
        supplier_invoice_ref=ref,
    )
    post_expense_shadow_safe(db, purchase)
    return purchase

"""تقرير أرباح/مصروفات قسم المغسلة — إيراد فواتير الغرف ناقص المشتريات والرواتب."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from modules.hotel.booking_models import HotelBooking, HotelBookingService
from modules.hotel.folio import is_laundry_service
from modules.hotel.models import HotelRoom
from modules.hr.models import Employee, HrDepartment, PayrollEntry, PayrollStatus
from modules.payments.models import Purchase, PurchaseKind

ZERO = Decimal("0.000")
_TRIPOLI = ZoneInfo("Africa/Tripoli")


def _q(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.001"))


def _day_start_utc(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=_TRIPOLI).astimezone(timezone.utc)


def _day_end_utc(d: date) -> datetime:
    return datetime.combine(d, time.max, tzinfo=_TRIPOLI).astimezone(timezone.utc)


def is_laundry_expense_category(category: str | None) -> bool:
    """تصنيف مصروف يخص المغسلة (مشتريات/تشغيل مسجّلة على القسم)."""
    cat = (category or "").strip()
    if not cat:
        return False
    low = cat.casefold()
    if "مغسلة" in cat or "laundry" in low:
        return True
    return False


def employee_is_laundry_staff(emp: Employee | None) -> bool:
    if emp is None:
        return False
    if bool(getattr(emp, "is_laundry_staff", False)):
        return True
    dept = getattr(emp, "department", None)
    code = (getattr(dept, "code", None) or "").strip().upper()
    if code == "LAUNDRY":
        return True
    name = (getattr(dept, "name_ar", None) or "").strip()
    return "مغسلة" in name


@dataclass
class LaundryRevenueRow:
    service_id: int
    sale_id: int | None
    booking_id: int
    booking_ref: str
    room_number: str
    guest_name: str
    title: str
    amount: Decimal
    at: datetime | None


@dataclass
class LaundryExpenseRow:
    purchase_id: int
    category: str
    supplier: str
    note: str
    amount: Decimal
    at: datetime | None
    kind: str  # purchase | salary


@dataclass
class LaundryPnlReport:
    date_from: date
    date_to: date
    revenue_total: Decimal = ZERO
    purchase_expense_total: Decimal = ZERO
    salary_expense_total: Decimal = ZERO
    expense_total: Decimal = ZERO
    net: Decimal = ZERO
    revenue_rows: list[LaundryRevenueRow] = field(default_factory=list)
    purchase_rows: list[LaundryExpenseRow] = field(default_factory=list)
    salary_rows: list[LaundryExpenseRow] = field(default_factory=list)

    @property
    def revenue_count(self) -> int:
        return len(self.revenue_rows)

    @property
    def expense_count(self) -> int:
        return len(self.purchase_rows) + len(self.salary_rows)


def laundry_revenue_in_period(
    db: Session, *, date_from: date, date_to: date
) -> tuple[list[LaundryRevenueRow], Decimal]:
    start = _day_start_utc(date_from)
    end = _day_end_utc(date_to)
    svc_rows = list(
        db.scalars(
            select(HotelBookingService)
            .where(
                HotelBookingService.created_at >= start,
                HotelBookingService.created_at <= end,
                or_(
                    HotelBookingService.service_code == "LAUNDRY",
                    HotelBookingService.name_ar.ilike("%مغسلة%"),
                ),
            )
            .order_by(
                HotelBookingService.created_at.desc(),
                HotelBookingService.id.desc(),
            )
        ).all()
    )
    out: list[LaundryRevenueRow] = []
    total = ZERO
    for svc in svc_rows:
        code = (getattr(svc, "service_code", None) or "").strip().upper()
        name = (svc.name_ar or "").strip()
        if code != "LAUNDRY" and not is_laundry_service(name):
            continue
        amount = _q(svc.line_total)
        booking = db.get(HotelBooking, int(svc.booking_id))
        room_number = "—"
        guest_name = "—"
        booking_ref = "—"
        if booking is not None:
            guest_name = (booking.guest_name or "").strip() or "—"
            booking_ref = (booking.reference or "").strip() or f"#{booking.id}"
            if booking.room_id:
                room = db.get(HotelRoom, int(booking.room_id))
                if room is not None:
                    room_number = str(room.number or "—")
        out.append(
            LaundryRevenueRow(
                service_id=int(svc.id),
                sale_id=int(svc.sale_id) if svc.sale_id else None,
                booking_id=int(svc.booking_id),
                booking_ref=booking_ref,
                room_number=room_number,
                guest_name=guest_name,
                title=name or "طلب مغسلة",
                amount=amount,
                at=svc.created_at,
            )
        )
        total += amount
    return out, total.quantize(Decimal("0.001"))


def laundry_purchase_expenses_in_period(
    db: Session, *, date_from: date, date_to: date
) -> tuple[list[LaundryExpenseRow], Decimal]:
    start = _day_start_utc(date_from)
    end = _day_end_utc(date_to)
    rows = list(
        db.scalars(
            select(Purchase)
            .where(
                Purchase.kind == PurchaseKind.EXPENSE,
                Purchase.created_at >= start,
                Purchase.created_at <= end,
            )
            .order_by(Purchase.created_at.desc(), Purchase.id.desc())
        ).all()
    )
    out: list[LaundryExpenseRow] = []
    total = ZERO
    for p in rows:
        cat = (p.expense_category or "").strip()
        if cat == "رواتب":
            # الرواتب تُحسب من بنود الموظفين — لا نضاعف قيد الدفعة الموحّد
            continue
        if not is_laundry_expense_category(cat):
            continue
        amount = _q(p.amount)
        out.append(
            LaundryExpenseRow(
                purchase_id=int(p.id),
                category=cat or "مغسلة",
                supplier=(p.supplier or "").strip() or "—",
                note=(p.note or "").strip() or "",
                amount=amount,
                at=p.created_at,
                kind="purchase",
            )
        )
        total += amount
    return out, total.quantize(Decimal("0.001"))


def laundry_salary_expenses_in_period(
    db: Session, *, date_from: date, date_to: date
) -> tuple[list[LaundryExpenseRow], Decimal]:
    """رواتب موظفي المغسلة المدفوعة خلال الفترة."""
    start = _day_start_utc(date_from)
    end = _day_end_utc(date_to)
    entries = list(
        db.scalars(
            select(PayrollEntry)
            .options(
                selectinload(PayrollEntry.employee).selectinload(Employee.department),
                selectinload(PayrollEntry.run),
            )
            .where(
                PayrollEntry.paid_at.is_not(None),
                PayrollEntry.paid_at >= start,
                PayrollEntry.paid_at <= end,
            )
            .order_by(PayrollEntry.paid_at.desc(), PayrollEntry.id.desc())
        ).all()
    )
    out: list[LaundryExpenseRow] = []
    total = ZERO
    for e in entries:
        run = e.run
        if run is not None and run.status != PayrollStatus.PAID:
            continue
        emp = e.employee
        if not employee_is_laundry_staff(emp):
            continue
        amount = _q(e.net_pay)
        if amount <= 0:
            continue
        emp_name = (getattr(emp, "full_name_ar", None) or "").strip()
        if not emp_name:
            emp_name = f"موظف #{e.employee_id}"
        label = (getattr(run, "label", None) or "").strip() if run else ""
        out.append(
            LaundryExpenseRow(
                purchase_id=int(e.paid_purchase_id or 0),
                category="رواتب مغسلة",
                supplier=emp_name,
                note=label or f"راتب #{e.id}",
                amount=amount,
                at=e.paid_at,
                kind="salary",
            )
        )
        total += amount
    return out, total.quantize(Decimal("0.001"))


def build_laundry_pnl_report(
    db: Session, *, date_from: date, date_to: date
) -> LaundryPnlReport:
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    revenue_rows, revenue_total = laundry_revenue_in_period(
        db, date_from=date_from, date_to=date_to
    )
    purchase_rows, purchase_total = laundry_purchase_expenses_in_period(
        db, date_from=date_from, date_to=date_to
    )
    salary_rows, salary_total = laundry_salary_expenses_in_period(
        db, date_from=date_from, date_to=date_to
    )
    expense_total = (purchase_total + salary_total).quantize(Decimal("0.001"))
    net = (revenue_total - expense_total).quantize(Decimal("0.001"))
    return LaundryPnlReport(
        date_from=date_from,
        date_to=date_to,
        revenue_total=revenue_total,
        purchase_expense_total=purchase_total,
        salary_expense_total=salary_total,
        expense_total=expense_total,
        net=net,
        revenue_rows=revenue_rows,
        purchase_rows=purchase_rows,
        salary_rows=salary_rows,
    )


def ensure_laundry_hr_department(db: Session) -> HrDepartment:
    """قسم HR «المغسلة» — لربط الموظفين بالتقارير."""
    row = db.scalar(select(HrDepartment).where(HrDepartment.code == "LAUNDRY"))
    if row is not None:
        row.is_active = True
        if not (row.name_ar or "").strip():
            row.name_ar = "المغسلة"
        return row
    row = HrDepartment(
        name_ar="المغسلة",
        code="LAUNDRY",
        sort_order=75,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row

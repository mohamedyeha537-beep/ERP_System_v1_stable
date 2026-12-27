"""سياسة التأخير والإضافي: عتبات، خصم/ساعة، مكافأة/ساعة، موافقة الإضافي."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hr.models import (
    AttendanceRecord,
    BonusStatus,
    DeductionStatus,
    Employee,
    EmployeeBonus,
    EmployeeDeduction,
    EmployeeHoliday,
    OvertimeApprovalStatus,
)


def _money(val: Decimal | float | int | str | None) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.001"))


def _hours_from_minutes(minutes: int) -> Decimal:
    return (Decimal(max(0, int(minutes))) / Decimal("60")).quantize(Decimal("0.001"))


def contract_hours_per_day(emp: Employee | None, *, fallback: Decimal | float | int = 8) -> Decimal:
    """ساعات العقد اليومية للموظف — ليست افتراضاً عاماً لكل الموظفين."""
    if emp is not None:
        raw = getattr(emp, "standard_hours_per_day", None)
        try:
            hours = Decimal(str(raw if raw is not None else 0))
        except Exception:  # noqa: BLE001
            hours = Decimal("0")
        if hours > 0:
            return min(Decimal("24"), hours).quantize(Decimal("0.01"))
    try:
        fb = Decimal(str(fallback or 8))
    except Exception:  # noqa: BLE001
        fb = Decimal("8")
    if fb <= 0:
        fb = Decimal("8")
    return min(Decimal("24"), fb).quantize(Decimal("0.01"))


def effective_late_grace_minutes(emp: Employee | None, schedule_grace: int) -> int:
    if emp is not None and emp.late_grace_minutes is not None:
        return max(0, min(240, int(emp.late_grace_minutes)))
    return max(0, int(schedule_grace or 0))


def effective_overtime_threshold_minutes(emp: Employee | None) -> int:
    if emp is None:
        return 0
    return max(0, min(480, int(emp.overtime_threshold_minutes or 0)))


def late_deduction_amount(emp: Employee | None, late_minutes: int) -> Decimal:
    if emp is None or late_minutes <= 0:
        return Decimal("0.000")
    rate = _money(emp.late_deduction_per_hour)
    if rate <= 0:
        return Decimal("0.000")
    return (_hours_from_minutes(late_minutes) * rate).quantize(Decimal("0.001"))


def overtime_bonus_amount(emp: Employee | None, approved_ot_minutes: int) -> Decimal:
    if emp is None or approved_ot_minutes <= 0:
        return Decimal("0.000")
    rate = _money(emp.overtime_bonus_per_hour)
    if rate <= 0:
        # احتياطي: أجر الساعة × المضاعف إن وُجد أجر ساعة
        hourly = _money(emp.hourly_rate)
        if hourly <= 0:
            return Decimal("0.000")
        mult = _money(emp.overtime_multiplier) or Decimal("1")
        rate = (hourly * mult).quantize(Decimal("0.001"))
    return (_hours_from_minutes(approved_ot_minutes) * rate).quantize(Decimal("0.001"))


def holiday_date_on(check_in: datetime) -> date:
    from app.datetime_local import to_local

    local = to_local(check_in)
    if local is not None:
        return local.date()
    aware = check_in if check_in.tzinfo else check_in.replace(tzinfo=timezone.utc)
    return aware.date()


def employee_has_holiday(db: Session, employee_id: int, check_in: datetime) -> bool:
    day = holiday_date_on(check_in)
    row = db.scalar(
        select(EmployeeHoliday.id).where(
            EmployeeHoliday.employee_id == employee_id,
            EmployeeHoliday.holiday_date == day,
        )
    )
    return row is not None


def list_employee_holidays(db: Session, employee_id: int) -> list[EmployeeHoliday]:
    return list(
        db.scalars(
            select(EmployeeHoliday)
            .where(EmployeeHoliday.employee_id == employee_id)
            .order_by(EmployeeHoliday.holiday_date.asc())
        ).all()
    )


def replace_employee_holidays(
    db: Session,
    employee_id: int,
    dates: list[date],
    *,
    note: str | None = None,
) -> int:
    existing = list(
        db.scalars(
            select(EmployeeHoliday).where(EmployeeHoliday.employee_id == employee_id)
        ).all()
    )
    for row in existing:
        db.delete(row)
    db.flush()
    uniq = sorted({d for d in dates if d is not None})
    for d in uniq:
        db.add(
            EmployeeHoliday(
                employee_id=employee_id,
                holiday_date=d,
                note=(note or "").strip() or None,
            )
        )
    db.flush()
    return len(uniq)


def expand_holiday_date_text(raw: str) -> list[date]:
    """يقبل أسطر تواريخ أو نطاقاً YYYY-MM-DD..YYYY-MM-DD."""
    from datetime import timedelta

    out: list[date] = []
    for line in (raw or "").replace(",", "\n").splitlines():
        s = line.strip()
        if not s:
            continue
        if ".." in s:
            left, _, right = s.partition("..")
            try:
                d0 = date.fromisoformat(left.strip()[:10])
                d1 = date.fromisoformat(right.strip()[:10])
            except ValueError:
                continue
            if d1 < d0:
                d0, d1 = d1, d0
            cur = d0
            for _ in range(91):  # حد أقصى 90 يوماً للنطاق
                out.append(cur)
                if cur >= d1:
                    break
                cur = cur + timedelta(days=1)
            continue
        try:
            out.append(date.fromisoformat(s[:10]))
        except ValueError:
            continue
    return out


def holidays_in_period(
    db: Session, employee_id: int, start: datetime, end: datetime
) -> list[date]:
    """عطلات الموظف داخل [start, end)."""
    from app.datetime_local import to_local

    s_local = to_local(start)
    e_local = to_local(end)
    s_day = s_local.date() if s_local else start.date()
    e_day = e_local.date() if e_local else end.date()
    rows = list_employee_holidays(db, employee_id)
    return [r.holiday_date for r in rows if s_day <= r.holiday_date < e_day]


def is_expected_work_day(db: Session, employee_id: int, day: date) -> bool:
    """هل يُتوقَّع حضور في هذا التاريخ؟ (ليس راحة أسبوعية ولا عطلة مسجّلة)."""
    from datetime import datetime, timezone

    from modules.hr.schedule import resolve_effective_schedule

    probe = datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc)
    spec = resolve_effective_schedule(
        db, employee_id=employee_id, check_in=probe, work_shift=None
    )
    if spec is None:
        return True
    return not bool(spec.is_rest_day)


def count_expected_work_days(
    db: Session, employee_id: int, start: datetime, end: datetime
) -> int:
    from datetime import timedelta

    from app.datetime_local import to_local

    s_local = to_local(start)
    e_local = to_local(end)
    cur = s_local.date() if s_local else start.date()
    end_day = e_local.date() if e_local else end.date()
    n = 0
    guard = 0
    while cur < end_day and guard < 400:
        if is_expected_work_day(db, employee_id, cur):
            n += 1
        cur = cur + timedelta(days=1)
        guard += 1
    return n


def paid_holiday_hours_in_period(
    db: Session, employee_id: int, start: datetime, end: datetime
) -> Decimal:
    """ساعات عطلة مدفوعة: أيام العطل المسجّلة دون حضور فعلي — لا تُحسب غياباً."""
    emp = db.get(Employee, employee_id)
    if emp is None:
        return Decimal("0.00")
    contract = contract_hours_per_day(emp)
    holidays = holidays_in_period(db, employee_id, start, end)
    if not holidays:
        return Decimal("0.00")

    from modules.hr.service import list_attendance

    recs = list_attendance(
        db, employee_id=employee_id, start=start, end=end, limit=10_000
    )
    attended: set[date] = set()
    for r in recs:
        if r.check_out is None:
            continue
        attended.add(holiday_date_on(r.check_in))

    total = Decimal("0")
    for d in holidays:
        if d in attended:
            continue
        total += contract
    return total.quantize(Decimal("0.01"))


def apply_late_deduction_for_record(db: Session, rec: AttendanceRecord) -> EmployeeDeduction | None:
    emp = db.get(Employee, rec.employee_id)
    amt = late_deduction_amount(emp, int(rec.late_minutes or 0))
    if amt <= 0:
        return None
    try:
        from modules.hr.service import create_employee_deduction

        return create_employee_deduction(
            db,
            employee_id=rec.employee_id,
            amount=amt,
            note=f"خصم تأخير تلقائي — حضور #{rec.id} ({rec.late_minutes} د)",
            source_type="attendance_late",
            source_id=rec.id,
        )
    except Exception:  # noqa: BLE001 — مكرر أو مبلغ صفر
        return None


def apply_overtime_bonus_for_record(
    db: Session, rec: AttendanceRecord, *, created_by_id: int | None = None
) -> EmployeeBonus | None:
    if rec.overtime_approval_status != OvertimeApprovalStatus.APPROVED:
        return None
    emp = db.get(Employee, rec.employee_id)
    mins = int(rec.approved_overtime_minutes or 0)
    amt = overtime_bonus_amount(emp, mins)
    if amt <= 0:
        return None
    note_tag = f"attendance_ot:{rec.id}"
    existing = list(
        db.scalars(
            select(EmployeeBonus).where(
                EmployeeBonus.employee_id == rec.employee_id,
                EmployeeBonus.status != BonusStatus.CANCELLED,
            )
        ).all()
    )
    if any(note_tag in (b.note or "") for b in existing):
        return None
    from modules.hr.service import create_employee_bonus

    return create_employee_bonus(
        db,
        employee_id=rec.employee_id,
        amount=amt,
        note=f"مكافأة إضافي معتمد — حضور #{rec.id} ({mins} د) [{note_tag}]",
        created_by_id=created_by_id,
    )


def cancel_pending_late_deduction(db: Session, attendance_id: int) -> None:
    rows = list(
        db.scalars(
            select(EmployeeDeduction).where(
                EmployeeDeduction.source_type == "attendance_late",
                EmployeeDeduction.source_id == attendance_id,
                EmployeeDeduction.status == DeductionStatus.OUTSTANDING,
            )
        ).all()
    )
    for d in rows:
        d.status = DeductionStatus.CANCELLED
        d.resolved_at = datetime.now(timezone.utc)
    if rows:
        db.flush()

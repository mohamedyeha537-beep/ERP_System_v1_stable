"""تحليل الحضور مقابل وردية العمل: تأخير، انصراف مبكر، ساعات إضافية."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from app.datetime_local import ensure_utc, to_local
from modules.hr.models import AttendanceRecord, OvertimeApprovalStatus, WorkShift
from modules.hr.schedule import DayScheduleSpec, spec_from_shift, validate_hhmm


def _ensure_aware(dt: datetime) -> datetime:
    return ensure_utc(dt)


def _as_local(dt: datetime) -> datetime:
    local = to_local(_ensure_aware(dt))
    if not isinstance(local, datetime):
        return _ensure_aware(dt)
    return local


def _shift_datetime(base: datetime, hhmm: str) -> datetime:
    parts = (hhmm or "00:00").strip().split(":")
    h = int(parts[0]) if parts and parts[0].isdigit() else 0
    m = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    return base.replace(hour=h, minute=m, second=0, microsecond=0)


def analyze_session(
    check_in: datetime,
    check_out: datetime,
    schedule: DayScheduleSpec | WorkShift | None,
    *,
    grace_override: int | None = None,
    overtime_threshold_minutes: int = 0,
) -> tuple[int, int, int]:
    """يُرجع (دقائق التأخير، دقائق الانصراف المبكر، دقائق الإضافي)."""
    if schedule is None:
        return 0, 0, 0
    if isinstance(schedule, WorkShift):
        schedule = spec_from_shift(schedule)

    check_in_utc = _ensure_aware(check_in)
    check_out_utc = _ensure_aware(check_out)
    if check_out_utc <= check_in_utc:
        return 0, 0, 0

    worked_min = int((check_out_utc - check_in_utc).total_seconds() // 60)
    if schedule.is_rest_day:
        # يوم راحة/عطلة: كل الدوام إضافي (يخضع لموافقة لاحقاً)
        return 0, 0, max(0, worked_min)

    check_in = _as_local(check_in_utc)
    check_out = _as_local(check_out_utc)
    sched_start = _shift_datetime(check_in, schedule.start_time)
    sched_end = _shift_datetime(check_in, schedule.end_time)
    overnight = sched_end <= sched_start
    if overnight:
        sched_end += timedelta(days=1)
        # حضور بعد منتصف الليل يخص وردية الليلة السابقة
        end_h, end_m = sched_end.hour, sched_end.minute
        if (check_in.hour, check_in.minute) < (end_h, end_m):
            sched_start -= timedelta(days=1)
            sched_end -= timedelta(days=1)

    grace = (
        max(0, int(grace_override))
        if grace_override is not None
        else max(0, int(schedule.grace_minutes or 0))
    )
    allowed_start = sched_start + timedelta(minutes=grace)

    late = 0
    if check_in > allowed_start:
        late = int((check_in - allowed_start).total_seconds() // 60)

    early = 0
    if check_out < sched_end:
        early = int((sched_end - check_out).total_seconds() // 60)

    thr = max(0, int(overtime_threshold_minutes or 0))
    ot_start = sched_end + timedelta(minutes=thr)
    overtime = 0
    if check_out > ot_start:
        overtime = int((check_out - ot_start).total_seconds() // 60)

    std_min = int(float(schedule.work_hours or 8) * 60) + thr
    excess = max(0, worked_min - std_min)
    overtime = max(overtime, excess)

    return late, early, overtime


def apply_attendance_metrics(
    rec: AttendanceRecord,
    schedule: DayScheduleSpec | WorkShift | None,
    *,
    fallback_work_hours: Decimal | float | None = None,
    grace_override: int | None = None,
    overtime_threshold_minutes: int = 0,
) -> None:
    ot = 0
    if rec.check_out is None:
        rec.late_minutes = 0
        rec.early_leave_minutes = 0
        rec.overtime_minutes = 0
        rec.expected_work_hours = None
        return
    if schedule is None and fallback_work_hours is not None:
        check_in = _ensure_aware(rec.check_in)
        check_out = _ensure_aware(rec.check_out)
        worked_min = int((check_out - check_in).total_seconds() // 60)
        thr = max(0, int(overtime_threshold_minutes or 0))
        std_min = int(float(fallback_work_hours) * 60) + thr
        ot = max(0, worked_min - std_min)
        rec.late_minutes = 0
        rec.early_leave_minutes = 0
        rec.overtime_minutes = ot
        rec.expected_work_hours = Decimal(str(fallback_work_hours)).quantize(Decimal("0.01"))
    else:
        late, early, ot = analyze_session(
            rec.check_in,
            rec.check_out,
            schedule,
            grace_override=grace_override,
            overtime_threshold_minutes=overtime_threshold_minutes,
        )
        rec.late_minutes = late
        rec.early_leave_minutes = early
        rec.overtime_minutes = ot
        if isinstance(schedule, DayScheduleSpec):
            rec.expected_work_hours = schedule.work_hours
        elif isinstance(schedule, WorkShift):
            rec.expected_work_hours = Decimal(str(schedule.work_hours or 8)).quantize(
                Decimal("0.01")
            )
        else:
            rec.expected_work_hours = None
    if ot > 0:
        if rec.overtime_approval_status not in (
            OvertimeApprovalStatus.APPROVED,
            OvertimeApprovalStatus.REJECTED,
        ):
            rec.overtime_approval_status = OvertimeApprovalStatus.PENDING
            rec.approved_overtime_minutes = 0
    else:
        rec.overtime_approval_status = OvertimeApprovalStatus.NONE
        rec.approved_overtime_minutes = 0

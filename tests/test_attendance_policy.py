"""سياسة الحضور: عتبة الإضافي، خصم التأخير، مكافأة الإضافي المعتمد."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from modules.hr.attendance_policy import (
    late_deduction_amount,
    overtime_bonus_amount,
)
from modules.hr.schedule import DayScheduleSpec
from modules.hr.shift_attendance import analyze_session


def test_analyze_session_respects_overtime_threshold():
    start = datetime(2026, 5, 1, 6, 0, tzinfo=timezone.utc)  # 08:00 طرابلس
    end = start + timedelta(hours=9)  # ساعة بعد نهاية 16:00 إن كان 8 ساعات
    schedule = DayScheduleSpec(
        start_time="08:00",
        end_time="16:00",
        work_hours=Decimal("8"),
        grace_minutes=15,
    )
    # بدون عتبة: ساعة إضافي
    _, _, ot0 = analyze_session(start, end, schedule, overtime_threshold_minutes=0)
    assert ot0 == 60
    # عتبة 30 د: نصف ساعة إضافي فقط
    _, _, ot30 = analyze_session(start, end, schedule, overtime_threshold_minutes=30)
    assert ot30 == 30


def test_analyze_session_late_after_grace_override():
    check_in = datetime(2026, 5, 1, 6, 20, tzinfo=timezone.utc)  # 08:20 طرابلس
    check_out = datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc)  # 16:00 طرابلس
    schedule = DayScheduleSpec(
        start_time="08:00",
        end_time="16:00",
        work_hours=Decimal("8"),
        grace_minutes=5,
    )
    late, _, _ = analyze_session(
        check_in, check_out, schedule, grace_override=15
    )
    assert late == 5  # 20 - 15 = 5


def test_late_deduction_amount_from_rate():
    emp = SimpleNamespace(late_deduction_per_hour=Decimal("6.000"))
    assert late_deduction_amount(emp, 30) == Decimal("3.000")
    assert late_deduction_amount(emp, 0) == Decimal("0.000")


def test_overtime_bonus_uses_explicit_rate_or_hourly_fallback():
    emp = SimpleNamespace(
        overtime_bonus_per_hour=Decimal("10"),
        hourly_rate=Decimal("5"),
        overtime_multiplier=Decimal("1.5"),
    )
    assert overtime_bonus_amount(emp, 60) == Decimal("10.000")
    emp2 = SimpleNamespace(
        overtime_bonus_per_hour=Decimal("0"),
        hourly_rate=Decimal("4"),
        overtime_multiplier=Decimal("1.5"),
    )
    assert overtime_bonus_amount(emp2, 60) == Decimal("6.000")


def test_expand_holiday_date_text_supports_ranges():
    from datetime import date

    from modules.hr.attendance_policy import expand_holiday_date_text

    days = expand_holiday_date_text("2026-05-01\n2026-05-03..2026-05-05")
    assert date(2026, 5, 1) in days
    assert date(2026, 5, 3) in days
    assert date(2026, 5, 4) in days
    assert date(2026, 5, 5) in days
    assert len([d for d in days if d.month == 5]) == 4


def test_contract_hours_not_forced_to_eight():
    from modules.hr.attendance_policy import contract_hours_per_day
    from modules.hr.schedule import apply_employee_contract_hours, hhmm_plus_hours

    emp12 = SimpleNamespace(standard_hours_per_day=Decimal("12"))
    assert contract_hours_per_day(emp12) == Decimal("12.00")
    assert hhmm_plus_hours("08:00", Decimal("12")) == "20:00"

    short_shift = DayScheduleSpec(
        start_time="08:00",
        end_time="16:00",
        work_hours=Decimal("8"),
        grace_minutes=15,
    )
    adjusted = apply_employee_contract_hours(short_shift, emp12)
    assert adjusted.work_hours == Decimal("12.00")
    assert adjusted.end_time == "20:00"

    # دوام 12 ساعة حتى نهاية العقد = بدون إضافي
    start = datetime(2026, 5, 1, 6, 0, tzinfo=timezone.utc)  # 08:00 طرابلس
    end = start + timedelta(hours=12)
    late, early, ot = analyze_session(start, end, adjusted)
    assert late == 0
    assert early == 0
    assert ot == 0

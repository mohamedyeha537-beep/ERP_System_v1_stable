"""نافذة تقرير الحضور: كل الموظفين، والفترة تشمل البصمات الأقدم من 30 يوماً."""
from __future__ import annotations

from datetime import date

from modules.hr.attendance_report import parse_report_dates, resolve_report_employee_id


def test_default_window_covers_more_than_thirty_days():
    start, end = parse_report_dates(None, None, today=date(2026, 12, 4))
    assert end == date(2026, 12, 4)
    assert start == date(2026, 6, 7)
    assert (end - start).days == 180


def test_invalid_dates_fall_back_and_reversed_dates_are_ordered():
    start, end = parse_report_dates("not-a-date", "2026-10-01", today=date(2026, 12, 4))
    assert start == date(2026, 6, 7)
    assert end == date(2026, 10, 1)

    start, end = parse_report_dates("2026-11-01", "2026-09-01", today=date(2026, 12, 4))
    assert start == date(2026, 9, 1)
    assert end == date(2026, 11, 1)


def test_blank_employee_means_all_employees():
    assert resolve_report_employee_id(None, None) is None
    assert resolve_report_employee_id(None, "") is None
    assert resolve_report_employee_id(None, "0") is None
    assert resolve_report_employee_id(12, "") == 12
    assert resolve_report_employee_id(None, "35") == 35

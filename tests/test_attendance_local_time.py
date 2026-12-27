"""حضور يدوي وورديات على توقيت المتجر (طرابلس)، لا ساعة UTC."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.datetime_local import format_local_dt, parse_store_local_dt
from modules.hr.schedule import DayScheduleSpec
from modules.hr.shift_attendance import analyze_session
from modules.hr.zkbio_sync import punch_local_date


def _shift() -> DayScheduleSpec:
    return DayScheduleSpec(
        start_time="08:00",
        end_time="16:00",
        work_hours=Decimal("8"),
        grace_minutes=15,
    )


def test_datetime_local_form_is_store_wall_time_not_utc():
    stored = parse_store_local_dt("2026-12-20T07:02")
    assert stored == datetime(2026, 12, 20, 5, 2, tzinfo=timezone.utc)
    assert format_local_dt(stored, "%H:%M") == "07:02"


def test_datetime_local_blank_or_invalid_returns_none():
    assert parse_store_local_dt(None) is None
    assert parse_store_local_dt("") is None
    assert parse_store_local_dt("not-a-time") is None


def test_aware_form_value_converts_to_utc():
    stored = parse_store_local_dt("2026-12-20T07:02:00+02:00")
    assert stored == datetime(2026, 12, 20, 5, 2, tzinfo=timezone.utc)


def test_analyze_session_on_time_uses_tripoli_shift_hours():
    # 08:00–16:00 طرابلس = 06:00–14:00 UTC
    start = datetime(2026, 5, 1, 6, 0, tzinfo=timezone.utc)
    end = datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc)
    late, early, ot = analyze_session(start, end, _shift())
    assert late == 0
    assert early == 0
    assert ot == 0


def test_analyze_session_does_not_treat_utc_clock_as_shift_wall_time():
    # 08:00 UTC = 10:00 طرابلس → تأخير 120 د − سماح 15 = 105
    check_in = datetime(2026, 5, 1, 8, 0, tzinfo=timezone.utc)
    check_out = datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc)
    late, _, _ = analyze_session(check_in, check_out, _shift())
    assert late == 105


def test_analyze_session_naive_utc_storage_still_compares_local_shift():
    start = datetime(2026, 5, 1, 6, 20)  # 08:20 طرابلس، naive يُعامل كـ UTC
    end = datetime(2026, 5, 1, 14, 0)
    late, _, _ = analyze_session(start, end, _shift(), grace_override=15)
    assert late == 5


def test_overnight_shift_uses_local_end_next_morning():
    schedule = DayScheduleSpec(
        start_time="22:00",
        end_time="06:00",
        work_hours=Decimal("8"),
        grace_minutes=0,
    )
    start = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)  # 22:00 طرابلس
    end = datetime(2026, 5, 2, 4, 0, tzinfo=timezone.utc)  # 06:00 طرابلس
    late, early, ot = analyze_session(start, end, schedule)
    assert late == 0
    assert early == 0
    assert ot == 0


def test_overnight_late_arrival_after_midnight_uses_previous_shift_start():
    schedule = DayScheduleSpec(
        start_time="22:00",
        end_time="06:00",
        work_hours=Decimal("8"),
        grace_minutes=0,
    )
    # 00:30 طرابلس = 22:30 UTC اليوم السابق — متأخر ساعتين ونصف عن وردية 22:00
    check_in = datetime(2026, 5, 1, 22, 30, tzinfo=timezone.utc)
    check_out = datetime(2026, 5, 2, 4, 0, tzinfo=timezone.utc)
    late, early, _ot = analyze_session(check_in, check_out, schedule)
    assert late == 150
    assert early == 0


def test_punch_local_date_uses_tripoli_not_zk_shanghai_day():
    shanghai = timezone(timedelta(hours=8))
    morning = datetime(2026, 10, 31, 15, 1, 15, tzinfo=shanghai)
    assert punch_local_date(morning).isoformat() == "2026-10-31"
    after_shanghai_midnight = datetime(2026, 12, 20, 1, 0, tzinfo=shanghai)
    # 01:00 شنغهاي = 19:00 طرابلس في اليوم السابق
    assert punch_local_date(after_shanghai_midnight).isoformat() == "2026-12-19"


def test_device_snapshot_warns_when_terminal_has_no_activity(monkeypatch):
    from modules.hr.zkbio_config import ZkBioDbConfig
    from modules.hr import zkbio_sync

    class _Cur:
        def __init__(self):
            self._sql = ""

        def execute(self, sql, params=None):
            self._sql = sql

        def fetchone(self):
            if "iclock_transaction" in self._sql:
                shanghai = timezone(timedelta(hours=8))
                return (
                    datetime(2026, 10, 31, 16, 9, 24, tzinfo=shanghai),
                    "412",
                )
            return ("بيتك", "192.168.3.150", None, "UFS2255100070")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Conn:
        def cursor(self):
            return _Cur()

        def close(self):
            return None

    monkeypatch.setattr(zkbio_sync, "_connect", lambda cfg: _Conn())
    cfg = ZkBioDbConfig("h", 1, "d", "u", "p")
    snap = zkbio_sync._zk_device_snapshot(cfg)
    assert snap["device_online"] is False
    assert snap["last_punch_emp_code"] == "412"
    assert "10:09" in snap["last_punch_at"]  # 16:09+08 = 10:09 طرابلس
    assert "غير متصل" in snap["device_warning"]


def test_payroll_month_bounds_follow_tripoli_calendar():
    from modules.hr.service import _period_range

    start, end = _period_range(2026, 12)
    assert start == datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)


def test_overtime_threshold_still_counts_from_local_shift_end():
    start = datetime(2026, 5, 1, 6, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=9)  # 17:00 طرابلس
    _, _, ot0 = analyze_session(start, end, _shift(), overtime_threshold_minutes=0)
    assert ot0 == 60
    _, _, ot30 = analyze_session(start, end, _shift(), overtime_threshold_minutes=30)
    assert ot30 == 30

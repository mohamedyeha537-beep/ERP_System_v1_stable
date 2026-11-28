"""اختبارات وحدة للتسكين التلقائي."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from modules.hotel.auto_checkin import auto_check_in_due_at, list_due_auto_check_in


class _FakeDB:
    def __init__(self, settings: dict, bookings: list):
        self.settings = settings
        self.bookings = bookings

    def get(self, *_a, **_k):
        return None


def test_auto_check_in_due_at_uses_default_time(monkeypatch):
    db = SimpleNamespace()
    monkeypatch.setattr(
        "modules.hotel.auto_checkin.get_setting",
        lambda _db, key, default="": "15:30" if "check_in_time" in key else default,
    )
    monkeypatch.setattr(
        "app.datetime_local.now_local",
        lambda: datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc),
    )
    due = auto_check_in_due_at(db, date(2026, 9, 8))
    assert due.hour == 15 and due.minute == 30


def test_list_due_skips_future_before_checkin_time(monkeypatch):
    from modules.hotel.booking_models import BookingStatus, RecordKind

    b = SimpleNamespace(
        booking_status=BookingStatus.CONFIRMED,
        record_kind=RecordKind.BOOKING if hasattr(RecordKind, "BOOKING") else "BOOKING",
        check_in=date(2026, 9, 8),
        check_out=date(2026, 9, 10),
        room_id=1,
        id=1,
    )
    # Patch RecordKind comparison - use actual enum
    from modules.hotel.booking_models import RecordKind as RK

    b.record_kind = RK.BOOKING if hasattr(RK, "BOOKING") else list(RK)[0]

    monkeypatch.setattr(
        "modules.hotel.auto_checkin.auto_check_in_enabled", lambda _db: True
    )
    monkeypatch.setattr(
        "modules.hotel.auto_checkin.auto_check_in_due_at",
        lambda _db, d: datetime(d.year, d.month, d.day, 14, 0, tzinfo=timezone.utc),
    )

    class Scalars:
        def all(self):
            return [b]

    class FakeDB:
        def scalars(self, *_a, **_k):
            return Scalars()

    # before 14:00 — not due
    early = datetime(2026, 9, 8, 10, 0, tzinfo=timezone.utc)
    assert list_due_auto_check_in(FakeDB(), now=early) == []

    # after 14:00 — due
    late = datetime(2026, 9, 8, 14, 5, tzinfo=timezone.utc)
    assert list_due_auto_check_in(FakeDB(), now=late) == [b]

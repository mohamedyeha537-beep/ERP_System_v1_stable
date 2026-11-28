"""حماية ربط وجبات الشقة بفترة الحجز الحالي ومنع إعادة auto_link."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from modules.hotel.room_charge_admin import (
    DETACH_NOTE_MARKER,
    charge_in_stay_window,
    room_charge_was_explicitly_detached,
    sale_in_stay_window,
    stay_window_for_booking,
)


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def test_stay_window_ends_on_checkout_day():
    booking = SimpleNamespace(
        check_in=date(2026, 9, 1),
        check_out=date(2026, 9, 5),
        booking_status=SimpleNamespace(),  # not CHECKED_IN equality
    )
    # بدون حالة CHECKED_IN حقيقية — لا تمديد لليوم الحالي
    booking.booking_status = "CHECKED_OUT"
    start, end = stay_window_for_booking(booking)
    assert start.date() == date(2026, 9, 1)
    assert end.date() == date(2026, 9, 5)


def test_sale_outside_stay_rejected():
    booking = SimpleNamespace(
        check_in=date(2026, 9, 1),
        check_out=date(2026, 9, 5),
        booking_status="CHECKED_IN",
        created_at=_aware(datetime(2026, 9, 1, 10, 0)),
        checked_in_at=_aware(datetime(2026, 9, 1, 12, 0)),
    )
    sale = SimpleNamespace(created_at=_aware(datetime(2026, 8, 20, 9, 0)))
    assert sale_in_stay_window(sale, booking) is False


def test_early_checkin_sale_is_inside_window():
    booking = SimpleNamespace(
        check_in=date(2026, 10, 25),
        check_out=date(2026, 10, 26),
        booking_status="CHECKED_IN",
        created_at=_aware(datetime(2026, 10, 23, 8, 0)),
        checked_in_at=_aware(datetime(2026, 10, 23, 18, 0)),
    )
    sale = SimpleNamespace(created_at=_aware(datetime(2026, 10, 23, 18, 30)))
    assert sale_in_stay_window(sale, booking) is True
    booking = SimpleNamespace(
        check_in=date(2026, 9, 1),
        check_out=date(2026, 9, 5),
        booking_status="CHECKED_IN",
        created_at=_aware(datetime(2026, 9, 1, 10, 0)),
        checked_in_at=_aware(datetime(2026, 9, 1, 12, 0)),
    )
    sale = SimpleNamespace(created_at=_aware(datetime(2026, 9, 2, 18, 0)))
    assert sale_in_stay_window(sale, booking) is True


def test_detached_marker_blocks_relink():
    booking = SimpleNamespace(
        check_in=date.today() - timedelta(days=1),
        check_out=date.today() + timedelta(days=2),
        booking_status="CHECKED_IN",
        created_at=_aware(datetime.now(timezone.utc) - timedelta(days=1)),
        checked_in_at=_aware(datetime.now(timezone.utc) - timedelta(days=1)),
    )
    sale = SimpleNamespace(created_at=_aware(datetime.now(timezone.utc)))
    rc = SimpleNamespace(
        sale=sale,
        created_at=_aware(datetime.now(timezone.utc)),
        note=f"عكس فاتورة | {DETACH_NOTE_MARKER}",
    )
    assert charge_in_stay_window(rc, booking) is True
    assert room_charge_was_explicitly_detached(rc) is True

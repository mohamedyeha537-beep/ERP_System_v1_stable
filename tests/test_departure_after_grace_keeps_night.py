"""المغادرة بعد نهاية السماح (15:00) تحتسب الليلة ولا تُلغى — قاعدة نظام."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_depart_grace_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.datetime_local import store_timezone  # noqa: E402
from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    check_in_booking,
    check_out_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.departure_settlement import (  # noqa: E402
    accommodation_after_early_departure,
    billable_departure_date,
)
from modules.hotel.late_checkout import (  # noqa: E402
    ensure_late_checkout_policy_defaults,
    ensure_overstay_nights_caught_up,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    invalidate_hotel_nav_badges()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            ensure_late_checkout_policy_defaults(session)
            set_setting(session, "hotel_late_checkout_enabled", "1")
            set_setting(session, "hotel_default_check_out_time", "12:00")
            set_setting(session, "hotel_late_checkout_grace_hours", "3")
            session.commit()
            yield session
            session.rollback()
    _fresh_db()


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _at(day: date, hhmm: str) -> datetime:
    h, m = [int(x) for x in hhmm.split(":")]
    return datetime(day.year, day.month, day.day, h, m, tzinfo=store_timezone())


def test_billable_departure_after_1500_adds_night(db) -> None:
    day = date(2026, 12, 18)
    assert billable_departure_date(db, day, when=_at(day, "14:59")) == day
    assert billable_departure_date(db, day, when=_at(day, "15:00")) == day + timedelta(
        days=1
    )
    assert billable_departure_date(db, day, when=_at(day, "16:56")) == day + timedelta(
        days=1
    )


def test_accommodation_keeps_night_after_grace(db) -> None:
    from modules.hotel.booking_models import HotelBooking, BookingStatus

    cin = date(2026, 12, 9)
    cout = date(2026, 12, 19)
    booking = HotelBooking(
        reference=f"T{uuid.uuid4().hex[:8]}",
        guest_name="اختبار",
        guest_type=GuestType.INDIVIDUAL,
        check_in=cin,
        check_out=cout,
        scheduled_check_out=cout,
        nightly_rate=Decimal("390.000"),
        accommodation_total=Decimal("3900.000"),
        stay_rate_slices='[{"nights": 10, "rate": "390.000"}]',
        booking_status=BookingStatus.CHECKED_IN,
    )
    # تخفيض إلى 18 قبل السماح → 9 ليال
    before = accommodation_after_early_departure(
        booking,
        actual_departure=date(2026, 12, 18),
        old_check_out=cout,
        db=db,
        departure_at=_at(date(2026, 12, 18), "14:00"),
    )
    assert before == Decimal("3510.000")

    booking.accommodation_total = Decimal("3900.000")
    booking.stay_rate_slices = '[{"nights": 10, "rate": "390.000"}]'
    after = accommodation_after_early_departure(
        booking,
        actual_departure=date(2026, 12, 18),
        old_check_out=cout,
        db=db,
        departure_at=_at(date(2026, 12, 18), "16:00"),
    )
    assert after == Decimal("3900.000")


def _booked_due_on(db, today: date):
    uid = _uid(db)
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    cin = today - timedelta(days=1)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل سماح",
        guest_phone="0912222222",
        guest_email=None,
        check_in=cin,
        check_out=today,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=booking.accommodation_total,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    check_in_booking(db, int(booking.id), room_id=int(room.id), user_id=uid)
    db.flush()
    db.refresh(booking)
    return booking, uid, today


def test_checkout_after_grace_does_not_cancel_overstay_night(db) -> None:
    """ensure_overstay يمدّد ثم المغادرة — لا يُلغى التمديد إن بعد 15:00."""
    today = date(2026, 12, 18)
    booking, uid, today = _booked_due_on(db, today)
    assert booking.check_out == today
    acc_before_extend = Decimal(str(booking.accommodation_total or 0))

    now_past = _at(today, "16:56")
    with patch("modules.hotel.late_checkout.now_local", return_value=now_past), patch(
        "modules.hotel.departure_settlement.now_local", return_value=now_past
    ), patch("app.datetime_local.now_local", return_value=now_past):
        applied = ensure_overstay_nights_caught_up(
            db, booking, now=now_past, notify=False
        )
        assert applied, "يجب احتساب ليلة التأخير بعد 15:00"
        db.refresh(booking)
        assert booking.check_out == today + timedelta(days=1)
        check_out_booking(
            db,
            int(booking.id),
            user_id=uid,
            actual_departure=today,
            post_as_debt=True,
        )
        db.refresh(booking)

    assert booking.check_out == today + timedelta(days=1)
    assert Decimal(str(booking.accommodation_total or 0)) >= (
        acc_before_extend + Decimal("390.000") - Decimal("0.001")
    )

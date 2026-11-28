"""حجزان في نفس اليوم بساعات مختلفة — لا تعارض إشغال."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hourly_same_day_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.availability import (  # noqa: E402
    has_room_conflict,
    stay_intervals_overlap,
)
from modules.hotel.booking_models import BookingStatus, GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    BookingError,
    adjust_stay_dates,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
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
            yield session
            session.rollback()
    _fresh_db()


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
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
    return rt, room


def _pay_confirm(db, booking, uid: int):
    methods = ensure_hotel_reception_payment_methods(db)
    cash = next(m for m in methods if (m.code or "").upper() == "CASH")
    record_payment(
        db,
        int(booking.id),
        amount=booking.accommodation_total,
        payment_method_id=int(cash.id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    db.flush()


def test_intervals_no_overlap_sequential_hours():
    d = date(2026, 9, 3)
    assert not stay_intervals_overlap(
        d, d, d, d,
        a_in_time="10:00", a_out_time="11:00",
        b_in_time="12:00", b_out_time="14:00",
    )
    assert stay_intervals_overlap(
        d, d, d, d,
        a_in_time="10:00", a_out_time="13:00",
        b_in_time="12:00", b_out_time="14:00",
    )


def test_two_same_day_bookings_different_hours(db):
    rt, room = _room(db)
    uid = _uid(db)
    d = date.today()
    a = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="صباحي",
        guest_phone="0500000001",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        check_in_time="10:00",
        check_out_time="11:00",
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm(db, a, uid)
    assert a.booking_status == BookingStatus.CONFIRMED
    assert a.check_in_time == "10:00"
    assert a.check_out_time == "11:00"

    assert not has_room_conflict(
        db,
        room_id=int(room.id),
        check_in=d,
        check_out=d,
        check_in_time="14:00",
        check_out_time="16:00",
    )

    b = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="مسائي",
        guest_phone="0500000002",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        check_in_time="14:00",
        check_out_time="16:00",
        user_id=uid,
        notify_created=False,
    )
    assert b.id != a.id
    assert b.check_in_time == "14:00"


def test_overlapping_hours_blocked(db):
    rt, room = _room(db)
    uid = _uid(db)
    d = date.today()
    a = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="أول",
        guest_phone="0500000003",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        check_in_time="10:00",
        check_out_time="13:00",
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm(db, a, uid)
    with pytest.raises(BookingError):
        create_booking(
            db,
            guest_type=GuestType.INDIVIDUAL,
            guest_name="متداخل",
            guest_phone="0500000004",
            guest_email=None,
            check_in=d,
            check_out=d,
            room_type_id=int(rt.id),
            room_id=int(room.id),
            check_in_time="12:00",
            check_out_time="15:00",
            user_id=uid,
            notify_created=False,
        )


def test_reschedule_to_short_same_day_with_hours(db):
    rt, room = _room(db)
    uid = _uid(db)
    tomorrow = date.today() + timedelta(days=1)
    b = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="تأجيل",
        guest_phone="0500000005",
        guest_email=None,
        check_in=tomorrow,
        check_out=tomorrow + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        check_in_time="14:00",
        check_out_time="12:00",
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm(db, b, uid)
    today = date.today()
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=today,
        new_check_out=today,
        new_check_in_time="09:00",
        new_check_out_time="10:00",
        user_id=uid,
    )
    assert out.check_in == today
    assert out.check_out == today
    assert out.check_in_time == "09:00"
    assert out.check_out_time == "10:00"
    assert out.nights == 1

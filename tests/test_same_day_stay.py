"""إقامة يومية (check_in == check_out) — تسكين ومغادرة بلا حظر."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_same_day_stay_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.availability import has_room_conflict, occupancy_checkout  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    check_in_booking,
    complete_departed_stay,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.checkin_stay import booking_night_count  # noqa: E402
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


def _admin_id(db) -> int:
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


def test_occupancy_checkout_same_day():
    d = date(2026, 9, 3)
    assert occupancy_checkout(d, d) == date(2026, 9, 4)
    assert occupancy_checkout(d, date(2026, 9, 5)) == date(2026, 9, 5)


def test_same_day_booking_found_on_dashboard_day(db):
    """إقامة يومية (وصول=مغادرة) يجب أن تظهر محجوزة وتفتح بطاقة الحجز لا حجزاً جديداً."""
    from modules.hotel.availability import (
        blocking_booking_on_date,
        booking_covers_calendar_day,
        open_booking_on_date,
        room_rentability_on_date,
    )

    d = date.today()
    assert booking_covers_calendar_day(d, d, d) is True
    assert booking_covers_calendar_day(d, d, d + timedelta(days=1)) is False

    rt, room = _room(db)
    uid = _admin_id(db)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="وصول يومي",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("390.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    db.flush()

    assert open_booking_on_date(db, int(room.id), d) is not None
    assert int(open_booking_on_date(db, int(room.id), d).id) == int(booking.id)
    assert blocking_booking_on_date(db, int(room.id), d) is not None
    avail, label, key, b, _up = room_rentability_on_date(db, room, d)
    assert avail is False
    assert key == "reserved"
    assert b is not None and int(b.id) == int(booking.id)
    assert "محجوزة" in label


def test_same_day_night_count_is_one(db):
    d = date.today()
    assert booking_night_count(db, check_in=d, check_out=d) == 1


def test_same_day_check_in_allowed(db):
    rt, room = _room(db)
    uid = _admin_id(db)
    d = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل يومي",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    assert booking.nights == 1
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("390.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    out = check_in_booking(db, int(booking.id), room_id=int(room.id), user_id=uid)
    assert out.booking_status == BookingStatus.CHECKED_IN


def test_same_day_check_in_with_explicit_arrival_date(db):
    """تسكين مع تاريخ وصول صريح = يوم الإقامة اليومية (مسار complete-departed)."""
    rt, room = _room(db)
    uid = _admin_id(db)
    d = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل يومي صريح",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("390.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    out = check_in_booking(
        db,
        int(booking.id),
        room_id=int(room.id),
        user_id=uid,
        actual_arrival=d,
        override_early_block=True,
    )
    assert out.booking_status == BookingStatus.CHECKED_IN
    assert out.check_in == d
    assert out.check_out == d


def test_complete_departed_same_day_stay(db):
    rt, room = _room(db)
    uid = _admin_id(db)
    d = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="غادر دون تسكين",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("390.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    db.flush()
    assert booking.booking_status == BookingStatus.CONFIRMED
    out = complete_departed_stay(
        db, int(booking.id), user_id=uid, credit_disposition="wallet"
    )
    assert out.booking_status == BookingStatus.CHECKED_OUT


def test_same_day_blocks_second_booking_same_room(db):
    rt, room = _room(db)
    uid = _admin_id(db)
    d = date.today()
    b = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="أول",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=d,
        check_out=d,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(b.id),
        amount=Decimal("390.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(b.id), user_id=uid)
    db.flush()
    assert has_room_conflict(
        db, room_id=int(room.id), check_in=d, check_out=d
    )
    assert not has_room_conflict(
        db,
        room_id=int(room.id),
        check_in=d + timedelta(days=1),
        check_out=d + timedelta(days=2),
    )

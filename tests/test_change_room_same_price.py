"""نقل الشقة يثبّت السعر والليالي إذا كان سعر الشقتين متساوياً."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_change_room_same_price_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType, RoomPhysicalStatus  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    change_room,
    check_in_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.stay_rate_slices import billed_nights  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402

Q = Decimal("0.001")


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


def _room(db, *, number: str, nightly: Decimal):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=nightly,
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=number,
        room_type_id=int(rt.id),
        nightly_price=nightly,
        is_active=True,
        physical_status=RoomPhysicalStatus.AVAILABLE,
    )
    db.add(room)
    db.flush()
    return rt, room


def _paid_booking(db, *, room, check_in: date, check_out: date, nightly: Decimal | None = None):
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل نقل سعر",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
        room_type_id=int(room.room_type_id),
        room_id=int(room.id),
        adults=1,
        children=0,
        nightly_rate=nightly,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal(str(booking.accommodation_total)),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    db.flush()
    return uid, booking


def test_checked_in_same_price_transfer_keeps_total_and_nights(db):
    today = date.today()
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    uid, booking = _paid_booking(
        db, room=room_a, check_in=today, check_out=today + timedelta(days=1)
    )
    check_in_booking(db, int(booking.id), room_id=int(room_a.id), user_id=uid)
    db.flush()
    db.refresh(booking)
    old_total = Decimal(str(booking.accommodation_total)).quantize(Q)
    old_nights = int(booking.nights)
    old_in, old_out = booking.check_in, booking.check_out
    old_slices = booking.stay_rate_slices

    out = change_room(
        db,
        int(booking.id),
        int(room_b.id),
        reason="طلب النزيل",
        transfer_date=today,
        user_id=uid,
    )
    db.flush()
    db.refresh(out)

    assert int(out.room_id) == int(room_b.id)
    assert out.check_in == old_in
    assert out.check_out == old_out
    assert int(out.nights) == old_nights
    assert billed_nights(out) == old_nights
    assert Decimal(str(out.accommodation_total)).quantize(Q) == old_total
    assert Decimal(str(out.nightly_rate)).quantize(Q) == Decimal("490.000")
    assert out.stay_rate_slices == old_slices
    assignment = out.room_assignments[-1]
    assert Decimal(str(assignment.price_delta)).quantize(Q) == Decimal("0.000")


def test_confirmed_same_price_transfer_keeps_booked_rate(db):
    start = date.today() + timedelta(days=3)
    end = start + timedelta(days=2)
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    uid, booking = _paid_booking(
        db,
        room=room_a,
        check_in=start,
        check_out=end,
        nightly=Decimal("450.000"),
    )
    db.refresh(booking)
    assert booking.booking_status == BookingStatus.CONFIRMED
    old_total = Decimal(str(booking.accommodation_total)).quantize(Q)
    assert old_total == Decimal("900.000")

    out = change_room(db, int(booking.id), int(room_b.id), reason="طلب النزيل", user_id=uid)
    db.flush()
    db.refresh(out)
    assert Decimal(str(out.accommodation_total)).quantize(Q) == old_total
    assert Decimal(str(out.nightly_rate)).quantize(Q) == Decimal("450.000")
    assert int(out.nights) == 2
    assert out.check_in == start
    assert out.check_out == end


def test_confirmed_different_price_transfer_reprices_same_nights(db):
    start = date.today() + timedelta(days=4)
    end = start + timedelta(days=2)
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("390.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    uid, booking = _paid_booking(db, room=room_a, check_in=start, check_out=end)
    db.refresh(booking)
    assert Decimal(str(booking.accommodation_total)).quantize(Q) == Decimal("780.000")

    out = change_room(db, int(booking.id), int(room_b.id), reason="سعر مختلف", user_id=uid)
    db.flush()
    db.refresh(out)
    assert int(out.nights) == 2
    assert out.check_in == start
    assert out.check_out == end
    assert Decimal(str(out.accommodation_total)).quantize(Q) == Decimal("980.000")
    assert Decimal(str(out.nightly_rate)).quantize(Q) == Decimal("490.000")
    assignment = out.room_assignments[-1]
    assert Decimal(str(assignment.price_delta)).quantize(Q) == Decimal("200.000")


def test_checked_in_different_price_reprices_remaining_nights_only(db):
    today = date.today()
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("390.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    uid, booking = _paid_booking(
        db, room=room_a, check_in=today, check_out=today + timedelta(days=2)
    )
    check_in_booking(db, int(booking.id), room_id=int(room_a.id), user_id=uid)
    db.flush()

    out = change_room(
        db,
        int(booking.id),
        int(room_b.id),
        reason="ترقية",
        transfer_date=today + timedelta(days=1),
        user_id=uid,
    )
    db.flush()
    db.refresh(out)
    assert int(out.nights) == 2
    assert out.check_out == today + timedelta(days=2)
    # ليلة أولى بالسعر القديم + ليلة متبقية بالسعر الجديد
    assert Decimal(str(out.accommodation_total)).quantize(Q) == Decimal("880.000")


def test_checked_in_different_price_same_day_does_not_add_night(db):
    today = date.today()
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("390.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    uid, booking = _paid_booking(
        db, room=room_a, check_in=today, check_out=today + timedelta(days=1)
    )
    check_in_booking(db, int(booking.id), room_id=int(room_a.id), user_id=uid)
    db.flush()

    out = change_room(
        db,
        int(booking.id),
        int(room_b.id),
        reason="ترقية يوم الوصول",
        transfer_date=today,
        user_id=uid,
    )
    db.flush()
    db.refresh(out)
    assert int(out.nights) == 1
    assert billed_nights(out) == 1
    assert out.check_in == today
    assert out.check_out == today + timedelta(days=1)
    assert Decimal(str(out.accommodation_total)).quantize(Q) == Decimal("490.000")
    assignment = out.room_assignments[-1]
    assert Decimal(str(assignment.price_delta)).quantize(Q) == Decimal("100.000")


def test_checkout_day_different_price_does_not_add_night(db):
    today = date.today()
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("390.000"))
    uid, booking = _paid_booking(
        db, room=room_a, check_in=today - timedelta(days=1), check_out=today
    )
    check_in_booking(db, int(booking.id), room_id=int(room_a.id), user_id=uid)
    db.flush()
    old_total = Decimal(str(booking.accommodation_total)).quantize(Q)

    out = change_room(
        db,
        int(booking.id),
        int(room_b.id),
        reason="نقل يوم المغادرة",
        transfer_date=today,
        user_id=uid,
    )
    db.flush()
    db.refresh(out)
    assert int(out.nights) == 1
    assert billed_nights(out) == 1
    assert Decimal(str(out.accommodation_total)).quantize(Q) == old_total
    assert old_total == Decimal("490.000")

"""نقل شقة في يوم المغادرة لا يُرفض بسبب «بدون سعر» إن كانت الشقة مسعّرة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_change_room_checkout_day_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import BookingStatus, RoomPhysicalStatus  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    change_room,
    check_in_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.pricing import room_can_be_priced  # noqa: E402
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


def _room(db, *, number: str, nightly: Decimal):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("120.000"),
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


def test_room_can_be_priced_empty_segment_with_nightly(db):
    _, room = _room(db, number="102", nightly=Decimal("390.000"))
    today = date.today()
    assert room_can_be_priced(db, room, seg_in=today, seg_out=today) is True


def test_change_room_on_checkout_day_allows_priced_target(db):
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    rt_a, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", nightly=Decimal("490.000"))
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", nightly=Decimal("390.000"))
    today = date.today()
    check_in_d = today - timedelta(days=1)
    check_out_d = today

    booking = create_booking(
        db,
        guest_name="نزيل نقل",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in_d,
        check_out=check_out_d,
        room_type_id=int(rt_a.id),
        room_id=int(room_a.id),
        adults=1,
        children=0,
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
    check_in_booking(db, int(booking.id), room_id=int(room_a.id), user_id=uid)
    db.flush()

    out = change_room(
        db,
        int(booking.id),
        int(room_b.id),
        reason="طلب النزيل",
        transfer_date=today,
        user_id=uid,
    )
    assert int(out.room_id) == int(room_b.id)
    assert out.booking_status == BookingStatus.CHECKED_IN

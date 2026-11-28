"""تبديل شقة لحجز مؤكد يشمل شققاً مشغولة الآن إن لم تتعارض التواريخ."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_change_room_confirmed_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    RoomPhysicalStatus,
)
from modules.hotel.booking_service import (  # noqa: E402
    available_rooms_for_change,
    change_room,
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


def _room(db, *, number: str, status: RoomPhysicalStatus):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=number,
        room_type_id=int(rt.id),
        is_active=True,
        physical_status=status,
    )
    db.add(room)
    db.flush()
    return rt, room


def test_confirmed_change_lists_occupied_room_if_dates_free(db):
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    _, room_a = _room(db, number=f"A{uuid.uuid4().hex[:4]}", status=RoomPhysicalStatus.AVAILABLE)
    _, room_b = _room(db, number=f"B{uuid.uuid4().hex[:4]}", status=RoomPhysicalStatus.OCCUPIED)
    room_b.guest_name = "نزيل حالي"
    db.flush()
    start = date.today() + timedelta(days=5)
    end = start + timedelta(days=2)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="حجز مؤكد تبديل",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=start,
        check_out=end,
        room_type_id=int(room_a.room_type_id),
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
    db.flush()
    db.refresh(booking)
    assert booking.booking_status == BookingStatus.CONFIRMED
    opts = available_rooms_for_change(db, booking)
    ids = {int(r.id) for r in opts}
    assert int(room_b.id) in ids

    out = change_room(db, int(booking.id), int(room_b.id), reason="طلب النزيل", user_id=uid)
    assert int(out.room_id) == int(room_b.id)

"""تراجع عن تسكين بالخطأ — يعيد الحجز «مؤكد» ويحرّر الشقة دون المساس بالمدفوعات."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_undo_check_in_{uuid.uuid4().hex[:8]}.db"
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
    HotelRoomType,
    RoomPhysicalStatus,
)
from modules.hotel.booking_service import (  # noqa: E402
    BookingError,
    check_in_booking,
    create_booking,
    record_payment,
    undo_check_in_booking,
)
from modules.hotel.models import HotelRoom  # noqa: E402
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


def _future_checked_in_booking(db):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"U{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    cin = date.today() + timedelta(days=13)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="تسكين بالخطأ",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=cin,
        check_out=cin + timedelta(days=3),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("1170.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    db.flush()
    check_in_booking(db, int(booking.id), room_id=int(room.id), user_id=uid)
    db.flush()
    return booking, room, uid


def test_undo_check_in_restores_confirmed_and_frees_room(db):
    booking, room, uid = _future_checked_in_booking(db)
    assert booking.booking_status == BookingStatus.CHECKED_IN
    paid_before = Decimal(str(booking.paid_amount))
    cin, cout = booking.check_in, booking.check_out

    out = undo_check_in_booking(
        db, int(booking.id), user_id=uid, reason="تسكين بالخطأ — الحجز مستقبلي"
    )
    db.flush()
    db.refresh(out)
    db.refresh(room)

    assert out.booking_status == BookingStatus.CONFIRMED
    assert out.checked_in_at is None
    assert out.checked_in_by_id is None
    assert out.check_in == cin and out.check_out == cout
    assert Decimal(str(out.paid_amount)) == paid_before
    assert room.physical_status == RoomPhysicalStatus.AVAILABLE


def test_undo_check_in_requires_reason(db):
    booking, _room, uid = _future_checked_in_booking(db)
    with pytest.raises(BookingError):
        undo_check_in_booking(db, int(booking.id), user_id=uid, reason=" ")


def test_undo_check_in_only_for_checked_in(db):
    booking, _room, uid = _future_checked_in_booking(db)
    undo_check_in_booking(db, int(booking.id), user_id=uid, reason="تسكين بالخطأ")
    db.flush()
    with pytest.raises(BookingError):
        undo_check_in_booking(db, int(booking.id), user_id=uid, reason="مرة ثانية")

"""تسكين إداري متأخر: لا يغيّر تواريخ الحجز، يسجّل وقت الإجراء فقط."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_late_admin_checkin_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    cancel_booking,
    check_in_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402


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


def _room(db):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"L{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    return rt, room


def _paid_booking(db, *, check_in: date, check_out: date):
    rt, room = _room(db)
    uid = _admin_id(db)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="تسكين متأخر",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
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
        amount=Decimal(str(booking.accommodation_total or 200)),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    set_setting(db, "hotel_checkin_stay_policy_enabled", "1")
    db.flush()
    return booking, room, uid


def test_late_checkin_keeps_booking_dates(db):
    yesterday = date.today() - timedelta(days=1)
    booking, room, uid = _paid_booking(db, check_in=yesterday, check_out=yesterday)
    out = check_in_booking(db, int(booking.id), room_id=int(room.id), user_id=uid)
    assert out.booking_status == BookingStatus.CHECKED_IN
    assert out.check_in == yesterday
    assert out.check_out == yesterday
    assert out.checked_in_at is not None


def test_late_checkin_with_today_as_actual_arrival_keeps_dates(db):
    """الموظف يضع «اليوم» في حقل الوصول الاختياري — لا يُعاد جدولة الحجز."""
    yesterday = date.today() - timedelta(days=1)
    booking, room, uid = _paid_booking(db, check_in=yesterday, check_out=yesterday)
    out = check_in_booking(
        db,
        int(booking.id),
        room_id=int(room.id),
        user_id=uid,
        actual_arrival=date.today(),
        override_early_block=True,
    )
    assert out.booking_status == BookingStatus.CHECKED_IN
    assert out.check_in == yesterday
    assert out.check_out == yesterday


def test_late_cancel_allowed_after_arrival_day(db):
    yesterday = date.today() - timedelta(days=1)
    booking, _room, uid = _paid_booking(
        db, check_in=yesterday, check_out=yesterday + timedelta(days=1)
    )
    out = cancel_booking(
        db, int(booking.id), user_id=uid, reason="إلغاء بعد نسيان التسكين", force_late=True
    )
    assert out.booking_status in (
        BookingStatus.CANCELLED,
        BookingStatus.LATE_CANCELLATION,
    )

def test_complete_departed_stay_allows_dirty_room(db):
    """نسي التسكين + شقة تحتاج تنظيف — إنهاء الإقامة لا يُحظر."""
    from modules.hotel.booking_models import RoomPhysicalStatus
    from modules.hotel.booking_service import complete_departed_stay

    yesterday = date.today() - timedelta(days=1)
    booking, room, uid = _paid_booking(db, check_in=yesterday, check_out=yesterday)
    room.physical_status = RoomPhysicalStatus.DIRTY
    db.flush()
    out = complete_departed_stay(db, int(booking.id), user_id=uid)
    assert out.booking_status == BookingStatus.CHECKED_OUT

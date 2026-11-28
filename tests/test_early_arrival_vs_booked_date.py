"""التسكين لا يغيّر تواريخ الحجز المكتوبة — التعديل يدوي فقط."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_early_vs_booked_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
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


def test_checkin_keeps_booked_dates_when_physical_arrival_earlier(db):
    """حجز 12→13 والتسكين مساء 11 → يبقى الحساب على تواريخ الحجز."""
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"E{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    booked_in = date(2026, 9, 12)
    booked_out = date(2026, 9, 13)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="رنا اختبار تواريخ محجوزة",
        guest_phone=f"094{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=booked_in,
        check_out=booked_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        user_id=uid,
        notify_created=False,
    )
    assert booking.check_in == booked_in
    assert Decimal(str(booking.accommodation_total)) == Decimal("390.000")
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
    set_setting(db, "hotel_checkin_stay_policy_enabled", "1")
    db.flush()

    actual = datetime(2026, 9, 11, 20, 4, tzinfo=ZoneInfo("Africa/Tripoli"))
    out = check_in_booking(
        db,
        int(booking.id),
        room_id=int(room.id),
        user_id=uid,
        actual_arrival_at=actual,
    )
    db.flush()
    db.refresh(out)
    assert out.check_in == booked_in
    assert out.first_chargeable_night == booked_in
    assert out.check_out == booked_out
    assert Decimal(str(out.accommodation_total)) == Decimal("390.000")
    assert out.checked_in_at is not None

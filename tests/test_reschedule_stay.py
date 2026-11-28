"""إعادة جدولة موعد الحجز قبل التسكين."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_reschedule_stay_{uuid.uuid4().hex[:8]}.db"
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


def _booking(db, check_in: date, check_out: date):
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
    uid = _uid(db)
    b = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="إعادة جدولة",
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
    nights = max(1, (check_out - check_in).days)
    record_payment(
        db,
        int(b.id),
        amount=Decimal("390.000") * nights,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(b.id), user_id=uid)
    db.flush()
    return b


def test_postpone_arrival_allowed(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=1))
    assert b.booking_status == BookingStatus.CONFIRMED
    new_in = today + timedelta(days=2)
    new_out = today + timedelta(days=3)
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=new_in,
        new_check_out=new_out,
        user_id=_uid(db),
    )
    assert out.check_in == new_in
    assert out.check_out == new_out


def test_same_day_reschedule_allowed(db):
    today = date.today()
    b = _booking(db, today + timedelta(days=1), today + timedelta(days=2))
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=today,
        new_check_out=today,
        user_id=_uid(db),
    )
    assert out.check_in == today
    assert out.check_out == today
    assert out.nights == 1


def test_cannot_reschedule_after_checkout_blocked_status(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=1))
    b.booking_status = BookingStatus.CHECKED_OUT
    db.flush()
    with pytest.raises(BookingError):
        adjust_stay_dates(
            db,
            int(b.id),
            new_check_in=today + timedelta(days=1),
            new_check_out=today + timedelta(days=2),
            user_id=_uid(db),
        )


def test_reschedule_with_hold_fee_adds_service_line(db):
    from modules.hotel.booking_models import HotelBookingService
    from sqlalchemy import select

    today = date.today()
    b = _booking(db, today, today + timedelta(days=1))
    rate = Decimal(str(b.nightly_rate or 0))
    assert rate > 0
    new_in = today + timedelta(days=3)
    new_out = today + timedelta(days=4)
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=new_in,
        new_check_out=new_out,
        charge_hold_fee=True,
        user_id=_uid(db),
    )
    assert out.check_in == new_in
    svc = db.scalars(
        select(HotelBookingService).where(HotelBookingService.booking_id == int(b.id))
    ).all()
    hold = [s for s in svc if "محجوزة" in (s.name_ar or "")]
    assert len(hold) == 1
    assert Decimal(str(hold[0].line_total)) == rate.quantize(Decimal("0.001"))

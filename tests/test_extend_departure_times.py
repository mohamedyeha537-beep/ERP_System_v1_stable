"""تمديد وتغيير المغادرة مع الساعات."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_extend_departure_times_{uuid.uuid4().hex[:8]}.db"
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
    change_departure_date,
    confirm_booking,
    create_booking,
    extend_stay,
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


def _booking(
    db,
    check_in: date,
    check_out: date,
    *,
    cin_t: str | None = None,
    cout_t: str | None = None,
):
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
        guest_name="تمديد ساعات",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        check_in_time=cin_t,
        check_out_time=cout_t,
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    nights = max(1, (check_out - check_in).days) if check_out != check_in else 1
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


def test_extend_by_later_hour_same_day(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=1), cin_t="14:00", cout_t="12:00")
    assert b.booking_status == BookingStatus.CONFIRMED
    out = extend_stay(
        db,
        int(b.id),
        today + timedelta(days=1),
        new_check_out_time="18:00",
        user_id=_uid(db),
    )
    assert out.check_out == today + timedelta(days=1)
    assert out.check_out_time == "18:00"


def test_extend_requires_later_time_or_date(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=1), cin_t="14:00", cout_t="12:00")
    with pytest.raises(BookingError):
        extend_stay(
            db,
            int(b.id),
            today + timedelta(days=1),
            new_check_out_time="11:00",
            user_id=_uid(db),
        )


def test_change_departure_earlier_hour_same_day(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=2), cin_t="14:00", cout_t="12:00")
    old_acc = Decimal(str(b.accommodation_total or 0))
    out, cancelled = change_departure_date(
        db,
        int(b.id),
        today + timedelta(days=2),
        new_check_out_time="10:00",
        user_id=_uid(db),
    )
    assert out.check_out_time == "10:00"
    assert cancelled == 0
    assert Decimal(str(out.accommodation_total or 0)) == old_acc


def test_change_departure_earlier_date_still_reprices(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=3), cin_t="14:00", cout_t="12:00")
    out, cancelled = change_departure_date(
        db,
        int(b.id),
        today + timedelta(days=2),
        new_check_out_time="12:00",
        user_id=_uid(db),
    )
    assert out.check_out == today + timedelta(days=2)
    assert cancelled >= 1


def test_extend_keeps_old_nights_and_prices_new_nights_at_current_rate(db):
    today = date.today()
    b = _booking(db, today, today + timedelta(days=7))
    room = db.get(HotelRoom, int(b.room_id))
    room.nightly_price = Decimal("490.000")
    rt = db.get(HotelRoomType, int(b.room_type_id))
    rt.base_price = Decimal("490.000")
    db.flush()
    out = extend_stay(
        db,
        int(b.id),
        today + timedelta(days=10),
        user_id=_uid(db),
    )
    assert Decimal(str(out.accommodation_total)) == Decimal("4200.000")
    assert Decimal(str(out.nightly_rate)) == Decimal("490.000")
    assert out.stay_rate_parts == [
        (7, Decimal("390.000")),
        (3, Decimal("490.000")),
    ]

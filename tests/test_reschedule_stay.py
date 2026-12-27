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
    check_in_booking,
    confirm_booking,
    create_booking,
    extend_stay,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.stay_rate_slices import billed_nights, parse_stay_rate_slices  # noqa: E402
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


def test_checked_in_can_correct_wrong_old_dates_to_one_night(db):
    """بعد تسكين بتاريخ قديم بالخطأ: تصحيح الوصول والمغادرة لليلة واحدة."""
    today = date.today()
    old_in = today - timedelta(days=3)
    b = _booking(db, old_in, today)
    check_in_booking(
        db,
        int(b.id),
        room_id=int(b.room_id),
        user_id=_uid(db),
        allow_unready_room=True,
    )
    db.flush()
    db.refresh(b)
    assert b.booking_status == BookingStatus.CHECKED_IN
    new_out = today + timedelta(days=1)
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=today,
        new_check_out=new_out,
        user_id=_uid(db),
    )
    assert out.check_in == today
    assert out.check_out == new_out
    assert int(out.nights or 0) == 1
    assert Decimal(str(out.accommodation_total or 0)) == Decimal("390.000")
    assert out.first_chargeable_night == today
    assert billed_nights(out) == 1
    assert parse_stay_rate_slices(out.stay_rate_slices) == [(1, Decimal("390.000"))]


def test_date_correction_then_extend_bills_only_calendar_nights(db):
    """تصحيح التواريخ بعد التسكين يجب أن يعيد كتابة الشرائح حتى لا يعيد التمديد الليالي الملغاة."""
    today = date.today()
    old_in = today - timedelta(days=3)
    b = _booking(db, old_in, today)
    check_in_booking(
        db,
        int(b.id),
        room_id=int(b.room_id),
        user_id=_uid(db),
        allow_unready_room=True,
    )
    db.flush()
    db.refresh(b)
    assert billed_nights(b) == 3
    out = adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=today,
        new_check_out=today + timedelta(days=1),
        user_id=_uid(db),
    )
    db.flush()
    assert int(out.nights or 0) == 1
    assert Decimal(str(out.accommodation_total or 0)) == Decimal("390.000")
    assert billed_nights(out) == 1

    extended = extend_stay(
        db,
        int(out.id),
        today + timedelta(days=2),
        user_id=_uid(db),
    )
    db.flush()
    assert int(extended.nights or 0) == 2
    assert billed_nights(extended) == 2
    assert Decimal(str(extended.accommodation_total or 0)) == Decimal("780.000")
    assert parse_stay_rate_slices(extended.stay_rate_slices) == [
        (2, Decimal("390.000"))
    ]


def test_checked_in_hold_fee_not_applied_on_date_correction(db):
    from modules.hotel.booking_models import HotelBookingService
    from sqlalchemy import select

    today = date.today()
    b = _booking(db, today - timedelta(days=2), today)
    check_in_booking(
        db,
        int(b.id),
        room_id=int(b.room_id),
        user_id=_uid(db),
        allow_unready_room=True,
    )
    db.flush()
    adjust_stay_dates(
        db,
        int(b.id),
        new_check_in=today,
        new_check_out=today + timedelta(days=1),
        charge_hold_fee=True,
        user_id=_uid(db),
    )
    svc = db.scalars(
        select(HotelBookingService).where(HotelBookingService.booking_id == int(b.id))
    ).all()
    hold = [s for s in svc if "محجوزة" in (s.name_ar or "")]
    assert hold == []


def test_checked_in_booking_card_exposes_date_correction(db):
    today = date.today()
    b = _booking(db, today - timedelta(days=3), today)
    check_in_booking(
        db,
        int(b.id),
        room_id=int(b.room_id),
        user_id=_uid(db),
        allow_unready_room=True,
    )
    db.commit()
    app = create_app()
    with TestClient(app) as client:
        client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        page = client.get(f"/admin/hotel/bookings/{int(b.id)}")
        assert page.status_code == 200
        assert "تصحيح تواريخ الإقامة" in page.text
        assert "booking-adjust-dates" in page.text
        csrf = ""
        marker = 'name="csrf_token" value="'
        idx = page.text.find(marker)
        if idx >= 0:
            csrf = page.text[idx + len(marker) :].split('"', 1)[0]
        posted = client.post(
            f"/admin/hotel/bookings/{int(b.id)}/adjust-stay",
            data={
                "csrf_token": csrf,
                "new_check_in": today.isoformat(),
                "new_check_out": (today + timedelta(days=1)).isoformat(),
                "new_check_in_time": "12:00",
                "new_check_out_time": "12:00",
            },
            follow_redirects=False,
        )
        assert posted.status_code == 302
        assert "error=" not in (posted.headers.get("location") or "")
    db.expire_all()
    db.refresh(b)
    assert b.check_in == today
    assert b.check_out == today + timedelta(days=1)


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

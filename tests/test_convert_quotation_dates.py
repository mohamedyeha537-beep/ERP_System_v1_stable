"""تحويل عرض السعر إلى حجز مع إمكانية ضبط تواريخ الإقامة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_convert_q_dates_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    QuotationStatus,
    RecordKind,
)
from modules.hotel.booking_service import (  # noqa: E402
    adjust_stay_dates,
    convert_quotation_to_booking,
    create_booking,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.settings.service import invalidate_settings_cache, set_setting  # noqa: E402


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


def _quotation(db, check_in: date, check_out: date):
    rt = HotelRoomType(
        name_ar=f"TQ-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"Q{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    q = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="شركة اختبار",
        guest_phone=f"092{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=_uid(db),
        notify_created=False,
        record_kind=RecordKind.QUOTATION,
        company_name="شركة اختبار",
    )
    q.quotation_status = QuotationStatus.ACCEPTED
    db.flush()
    return q


def test_convert_quotation_can_set_future_arrival(db):
    set_setting(db, "hotel_booking_prepayment_percent", "0")
    invalidate_settings_cache()
    today = date.today()
    q = _quotation(db, today, today + timedelta(days=1))
    target_in = date(today.year, 12, 12) if today.month == 12 and today.day <= 12 else today + timedelta(days=5)
    target_out = target_in + timedelta(days=1)
    out, siblings = convert_quotation_to_booking(
        db,
        int(q.id),
        user_id=_uid(db),
        auto_confirm=True,
        require_payment=True,
        payment_amount=Decimal("0"),
        payment_method_id=None,
        check_in=target_in,
        check_out=target_out,
        check_in_time="14:00",
        check_out_time="12:00",
    )
    assert siblings == []
    assert out.record_kind == RecordKind.BOOKING
    assert out.booking_status == BookingStatus.CONFIRMED
    assert out.check_in == target_in
    assert out.check_out == target_out


def test_confirmed_converted_booking_can_postpone_arrival(db):
    set_setting(db, "hotel_booking_prepayment_percent", "0")
    invalidate_settings_cache()
    today = date.today()
    q = _quotation(db, today, today + timedelta(days=1))
    b, _siblings = convert_quotation_to_booking(
        db,
        int(q.id),
        user_id=_uid(db),
        auto_confirm=True,
        require_payment=True,
        payment_amount=Decimal("0"),
        payment_method_id=None,
    )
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

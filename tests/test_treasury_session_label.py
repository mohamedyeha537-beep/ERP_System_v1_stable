"""خانة الجلسة في سجل الخزينة = رقم جلسة الاستقبال وليس مرجع الحجز."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_treasury_session_label_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType, HotelBookingPayment  # noqa: E402
from modules.hotel.booking_service import create_booking, record_payment  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.payments.models import PaymentMethodKind  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
)
from modules.payments.treasury_service import list_ledger_entries  # noqa: E402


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


def test_hotel_payment_session_label_is_shift_not_booking_ref(db):
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"T{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    opened = datetime.now(timezone.utc)
    shift = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.OPEN,
        user_id=uid,
        scheduled_start=opened,
        scheduled_end=opened + timedelta(hours=8),
        opened_at=opened,
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    db.add(shift)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل اختبار",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
        auto_confirm=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    pay = record_payment(
        db,
        booking_id=int(booking.id),
        amount=Decimal("50.000"),
        payment_method_id=int(recv["BANK"].id),
        is_deposit=True,
        user_id=uid,
        hotel_shift_id=int(shift.id),
        notify=False,
    )
    assert isinstance(pay, HotelBookingPayment)
    assert int(pay.hotel_shift_id) == int(shift.id)
    booking_ref = (booking.reference or "").strip()
    assert booking_ref  # مرجع حجز (غالباً hex) موجود لكن لا يُعرض كجلسة

    entries = list_ledger_entries(
        db,
        PaymentMethodKind.BANK,
        payment_method_id=int(recv["BANK"].id),
    )
    hotel_entries = [
        e for e in entries if e.source_kind == "hotel_pay" and e.source_id == int(pay.id)
    ]
    assert hotel_entries, "دفعة الحجز يجب أن تظهر في سجل المصرف"
    e = hotel_entries[0]
    assert e.session_label == f"استقبال #{shift.id}"
    assert e.session_label != booking_ref
    assert booking_ref not in (e.session_label or "")

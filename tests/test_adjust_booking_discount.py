"""تصحيح/إلغاء خصم أدمن على حجز قائم."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_adjust_discount_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelRoomType,
)
from modules.hotel.booking_service import (  # noqa: E402
    BookingError,
    adjust_booking_discount,
    create_booking,
)
from modules.hotel.models import HotelRoom  # noqa: E402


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


def _booking_with_discount(db):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("490.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    cin = today + timedelta(days=2)
    cout = cin + timedelta(days=4)  # 4 ليالٍ
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="فراس اختبار إعفاء",
        guest_phone=f"092{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=cin,
        check_out=cout,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        user_id=None,
        notify_created=False,
    )
    booking.booking_status = BookingStatus.CONFIRMED
    booking.discount_amount = Decimal("490.000")
    booking.internal_notes = "خصم أدمن: ليلة مجانية واحدة\nملاحظة أخرى"
    booking.paid_amount = Decimal("1470.000")
    from modules.hotel.booking_service import _recalc_payment_status

    _recalc_payment_status(db, booking)
    db.flush()
    db.refresh(booking)
    return booking


def test_clear_mistaken_free_night(db):
    booking = _booking_with_discount(db)
    assert Decimal(str(booking.discount_amount)) == Decimal("490.000")
    assert booking.payment_status == BookingPaymentStatus.FULLY_PAID

    out = adjust_booking_discount(
        db,
        int(booking.id),
        new_discount=Decimal("0"),
        user_id=None,
        reason="إعفاء طُبّق بالخطأ — ليلة مجانية",
    )
    db.flush()
    db.refresh(out)

    assert Decimal(str(out.discount_amount or 0)) == Decimal("0")
    assert Decimal(str(out.accommodation_total)) == Decimal("1960.000")
    assert out.payment_status == BookingPaymentStatus.PARTIALLY_PAID
    notes = out.internal_notes or ""
    assert "خصم أدمن:" not in notes
    assert "ملاحظة أخرى" in notes


def test_adjust_requires_reason(db):
    booking = _booking_with_discount(db)
    with pytest.raises(BookingError, match="سبب"):
        adjust_booking_discount(
            db,
            int(booking.id),
            new_discount=Decimal("0"),
            reason="ab",
        )


def test_adjust_rejects_noop(db):
    booking = _booking_with_discount(db)
    with pytest.raises(BookingError, match="لم يتغيّر"):
        adjust_booking_discount(
            db,
            int(booking.id),
            new_discount=Decimal("490"),
            reason="نفس المبلغ",
        )

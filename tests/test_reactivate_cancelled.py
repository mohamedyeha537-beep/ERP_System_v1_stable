"""إعادة تفعيل حجز ملغى (تصحيح إداري) مع تمديد المغادرة وإعادة التسعير."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_reactivate_cancelled_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    HotelRoomType,
)
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.cancellation_flow import (  # noqa: E402
    cancel_booking,
    reactivate_cancelled_booking,
)
from modules.hotel.models import HotelRoom  # noqa: E402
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


def _make_cancelled_booking(db, *, with_wallet: bool = False):
    set_setting(db, "hotel_cancel_before_arrival_fee", "FULL_REFUND")
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("250.000"),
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
    customer_id = None
    guest_phone = f"092{uuid.uuid4().hex[:7]}"
    if with_wallet:
        guest_phone = f"091{uuid.uuid4().hex[:7]}"
        cust = Customer(
            name=f"عميل-{uuid.uuid4().hex[:6]}",
            phone=guest_phone,
            customer_type=CustomerType.INDIVIDUAL,
            wallet_balance=Decimal("500.000"),
            is_active=True,
        )
        db.add(cust)
        db.flush()
        customer_id = int(cust.id)
    today = date.today()
    cin = today + timedelta(days=1)
    cout = cin + timedelta(days=2)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل تصحيح إلغاء",
        guest_phone=guest_phone,
        guest_email=None,
        check_in=cin,
        check_out=cout,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=customer_id,
        user_id=None,
        notify_created=False,
    )
    if customer_id:
        booking.customer_id = customer_id
        # تأكيد أن محفظة العميل المربوط عليها الرصيد (لا عميل هاتف آخر)
        linked = db.get(Customer, int(booking.customer_id))
        if linked is not None:
            linked.wallet_balance = Decimal("500.000")
    booking.booking_status = BookingStatus.CONFIRMED
    db.flush()
    original_total = Decimal(str(booking.accommodation_total or 0))
    cancel_booking(db, int(booking.id), user_id=None, reason="إلغاء بالخطأ للاختبار")
    db.flush()
    db.refresh(booking)
    assert booking.booking_status == BookingStatus.CANCELLED
    assert Decimal(str(booking.accommodation_total or 0)) == Decimal("0")
    return booking, original_total, cout


def test_reactivate_cancelled_restores_confirmed_and_pricing(db):
    booking, _original_total, original_cout = _make_cancelled_booking(db)
    # بعد الاسترداد الكامل غالباً check_out = check_in — نعيد المغادرة الأصلية
    out = reactivate_cancelled_booking(
        db,
        int(booking.id),
        user_id=None,
        reason="تصحيح: إلغاء بالخطأ — إعادة الحجز",
        new_check_out=original_cout,
        check_in_now=False,
    )
    db.flush()
    db.refresh(out)
    assert out.booking_status == BookingStatus.CONFIRMED
    assert out.check_out == original_cout
    assert Decimal(str(out.accommodation_total or 0)) > Decimal("0")


def test_reactivate_cancelled_with_wallet_and_check_in(db):
    booking, _original_total, original_cout = _make_cancelled_booking(
        db, with_wallet=True
    )
    new_out = original_cout + timedelta(days=1)
    out = reactivate_cancelled_booking(
        db,
        int(booking.id),
        user_id=None,
        reason="تصحيح إلغاء + خصم محفظة",
        new_check_out=new_out,
        check_in_now=True,
        wallet_amount=Decimal("100.000"),
    )
    db.flush()
    db.refresh(out)
    assert out.booking_status == BookingStatus.CHECKED_IN
    assert out.check_out == new_out
    assert Decimal(str(out.paid_amount or 0)) >= Decimal("100.000")
    assert Decimal(str(out.accommodation_total or 0)) > Decimal("0")


def test_reactivate_cancelled_rejects_non_cancelled(db):
    booking, _, original_cout = _make_cancelled_booking(db)
    reactivate_cancelled_booking(
        db,
        int(booking.id),
        reason="إعادة أولى",
        new_check_out=original_cout,
    )
    db.flush()
    with pytest.raises(Exception):
        reactivate_cancelled_booking(
            db,
            int(booking.id),
            reason="إعادة ثانية",
            new_check_out=original_cout,
        )

"""عكس استرداد خاطئ — استعادة paid_amount والدرج دون إخفاء سالب."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_revert_refund_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import Customer  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    GuestType,
    HotelBookingPaymentRefund,
)
from modules.hotel.booking_service import (  # noqa: E402
    create_booking,
    record_payment,
    refund_payment,
    revert_hotel_booking_payment_refund,
    transfer_booking_overpay_to_customer_wallet,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.shift_activity import compute_hotel_shift_activity  # noqa: E402
from modules.hotel.shift_close_rows import hotel_shift_expected_drawers  # noqa: E402
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    ensure_hotel_treasury_payment_methods,
    record_owner_capital,
)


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


def _fund_treasury(db) -> None:
    treas = ensure_hotel_treasury_payment_methods(db)
    record_owner_capital(
        db,
        to_payment_method_id=int(treas["CASH"].id),
        amount=Decimal("50000.000"),
        user_id=_admin_id(db),
        note="اختبار",
    )


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("590.000"),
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
    return rt, room


def test_revert_wrong_cash_refund_restores_drawer_and_wallet(db):
    """محاكاة حجز شركة: استرداد كاش خاطئ → عكس → محفظة."""
    _fund_treasury(db)
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    uid = _admin_id(db)

    opened = datetime.now(timezone.utc) - timedelta(hours=2)
    shift = HotelShift(
        property_id=1,
        shift_number=28,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.OPEN,
        user_id=uid,
        scheduled_start=opened,
        scheduled_end=opened + timedelta(hours=8),
        opened_at=opened,
        opening_cash=Decimal("410.000"),
        opening_bank=Decimal("1470.000"),
    )
    db.add(shift)
    db.flush()

    company = Customer(
        name="شركة زين اختبار",
        phone=f"091{uuid.uuid4().hex[:7]}",
        wallet_balance=Decimal("0"),
    )
    db.add(company)
    db.flush()

    rt, room = _room(db)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="شركة زين",
        company_name="شركة زين",
        company_contact_phone=company.phone,
        guest_phone=company.phone,
        guest_email=None,
        check_in=today - timedelta(days=3),
        check_out=today,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    booking.company_customer_id = int(company.id)
    booking.accommodation_total = Decimal("1770.000")
    db.flush()

    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("7840.000"),
        payment_method_id=int(cash_pm.id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    pay.hotel_shift_id = int(shift.id)
    db.flush()

    ref = refund_payment(
        db,
        int(pay.id),
        amount=Decimal("6070.000"),
        reason="استرداد رصيد عند تسجيل المغادرة",
        user_id=uid,
        payment_method_id=int(cash_pm.id),
        hotel_shift_id=int(shift.id),
    )
    db.flush()
    assert booking.paid_amount == Decimal("1770.000")
    assert booking.payment_status == BookingPaymentStatus.REFUNDED

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    exp_before, _, _, _ = hotel_shift_expected_drawers(db, shift, activity)
    net_cash_before = activity.booking_payments_cash

    revert_hotel_booking_payment_refund(
        db,
        int(ref.id),
        user_id=uid,
        reason="تصحيح استرداد كاش خاطئ",
    )
    db.flush()
    assert db.get(HotelBookingPaymentRefund, ref.id) is None
    assert booking.paid_amount == Decimal("7840.000")
    assert pay.is_refunded is False

    moved = transfer_booking_overpay_to_customer_wallet(
        db, booking, user_id=uid, note="فائض إلى محفظة الشركة"
    )
    db.flush()
    assert moved == Decimal("6070.000")
    db.refresh(company)
    assert company.wallet_balance == Decimal("6070.000")
    assert booking.paid_amount == Decimal("1770.000")
    assert booking.payment_status == BookingPaymentStatus.FULLY_PAID

    activity2 = compute_hotel_shift_activity(db, opened, end)
    exp_after, _, _, _ = hotel_shift_expected_drawers(db, shift, activity2)
    assert activity2.booking_payments_cash - net_cash_before == Decimal("6070.000")
    assert exp_after - exp_before == Decimal("6070.000")

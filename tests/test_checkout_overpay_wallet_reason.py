"""ترحيل فائض المغادرة للمحفظة — سبب الفشل الحقيقي + إيداع موجب في محفظة شركة مدينة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_overpay_reason_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.customers.service import adjust_wallet  # noqa: E402
from modules.hotel.booking_models import GuestType, HotelRoomType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    create_booking,
    record_payment,
    transfer_booking_overpay_to_customer_wallet,
)
from modules.hotel.models import HotelRoom  # noqa: E402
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


def test_positive_credit_allowed_on_company_wallet_in_debt(db):
    c = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="شركة مدينة",
        company_name="شركة مدينة",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("-1000.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    adjust_wallet(db, int(c.id), amount=Decimal("390.000"), note="فائض مغادرة")
    db.refresh(c)
    assert Decimal(str(c.wallet_balance)) == Decimal("-610.000")


def test_overpay_transfer_reports_invalid_phone_reason(db):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(number=f"P{uuid.uuid4().hex[:5]}", room_type_id=int(rt.id), is_active=True)
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    cin = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل هاتف خاطئ",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=cin,
        check_out=cin + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("780.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    booking.guest_phone = "+20 100 123"
    booking.customer_id = None
    db.flush()

    moved = transfer_booking_overpay_to_customer_wallet(db, booking, user_id=uid)

    assert moved == Decimal("0")
    reason = getattr(booking, "_overpay_transfer_error", "") or ""
    assert "الهاتف" in reason

"""فائض القبض على حجز مفتوح يذهب مرة واحدة إلى المحفظة ولا يبقى رصيداً على الشقة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_open_stay_surplus_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import Customer  # noqa: E402
from modules.customers.service import create_customer  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType, HotelRoomType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    create_booking,
    record_payment,
    restore_swept_surplus_to_open_stay,
    transfer_booking_overpay_to_customer_wallet,
)
from modules.hotel.folio import build_guest_account  # noqa: E402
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


def _stay(db, *, customer_id: int | None, overpay: bool = True):
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"S{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيلة مفتوحة",
        guest_phone="0926488876",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=customer_id,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    stay_total = Decimal(str(booking.accommodation_total or 0)).quantize(Decimal("0.001"))
    extra = Decimal("50.000") if overpay else Decimal("0")
    record_payment(
        db,
        int(booking.id),
        amount=(stay_total + extra).quantize(Decimal("0.001")),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    db.refresh(booking)
    return booking, uid


def test_open_stay_overpay_goes_to_the_wallet_once(db) -> None:
    customer = create_customer(
        db,
        phone="0926488876",
        name="هبة",
        customer_type="INDIVIDUAL",
    )
    booking, _uid = _stay(db, customer_id=int(customer.id))
    db.refresh(customer)
    guest = build_guest_account(db, int(booking.id))
    stay_paid = Decimal(str(booking.accommodation_total or 0)).quantize(Decimal("0.001"))
    assert booking.booking_status != BookingStatus.CHECKED_OUT
    assert guest.amount_credit == Decimal("0")
    assert guest.amount_due == Decimal("0")
    assert Decimal(str(booking.paid_amount or 0)) == stay_paid
    assert Decimal(str(customer.wallet_balance or 0)) == Decimal("50.000")


def test_restore_returns_swept_surplus_once(db) -> None:
    customer = create_customer(
        db,
        phone="0926488876",
        name="هبة",
        customer_type="INDIVIDUAL",
    )
    booking, uid = _stay(db, customer_id=int(customer.id), overpay=False)
    booking.paid_amount = (
        Decimal(str(booking.paid_amount or 0)) + Decimal("50.000")
    ).quantize(Decimal("0.001"))
    db.flush()
    moved = transfer_booking_overpay_to_customer_wallet(
        db,
        booking,
        user_id=uid,
        note=f"ترحيل فائض قبض إلى المحفظة — حجز {booking.reference}",
    )
    db.refresh(customer)
    db.refresh(booking)
    stay_paid = Decimal(str(booking.accommodation_total or 0)).quantize(Decimal("0.001"))
    assert moved == Decimal("50.000")
    assert Decimal(str(customer.wallet_balance)) == Decimal("50.000")
    assert Decimal(str(booking.paid_amount)) == stay_paid

    restored = restore_swept_surplus_to_open_stay(db, booking, user_id=uid)
    db.refresh(customer)
    db.refresh(booking)
    assert restored == Decimal("50.000")
    assert Decimal(str(customer.wallet_balance)) == Decimal("0")
    assert Decimal(str(booking.paid_amount)) == (stay_paid + Decimal("50.000"))
    assert restore_swept_surplus_to_open_stay(db, booking, user_id=uid) == Decimal("0")
    wallet_rows = list(
        db.query(Customer).filter(Customer.id == int(customer.id)).all()
    )
    assert Decimal(str(wallet_rows[0].wallet_balance or 0)) == Decimal("0")

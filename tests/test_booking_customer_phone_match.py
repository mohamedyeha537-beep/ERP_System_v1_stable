"""منع ربط الحجز/فائض المحفظة بعميل هاتفه لا يطابق الحجز."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_booking_cust_phone_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.customers.service import (  # noqa: E402
    resolve_customer_id_for_phone,
    sync_customer_from_hotel_booking,
)
from modules.hotel.booking_models import GuestType, HotelBooking  # noqa: E402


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


def test_resolve_drops_stale_customer_id(db) -> None:
    wrong = Customer(
        phone="0927278017",
        name="احمد رافع",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add(wrong)
    db.flush()
    assert (
        resolve_customer_id_for_phone(
            db, customer_id=int(wrong.id), phone="0913763222"
        )
        is None
    )
    assert resolve_customer_id_for_phone(
        db, customer_id=int(wrong.id), phone="0927278017"
    ) == int(wrong.id)


def test_sync_rebinds_when_phone_mismatches(db) -> None:
    wrong = Customer(
        phone="0927278017",
        name="احمد رافع",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    right = Customer(
        phone="0913763222",
        name="احمد الجازوي",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add_all([wrong, right])
    db.flush()
    booking = HotelBooking(
        reference=f"T{uuid.uuid4().hex[:7].upper()}",
        guest_name="راكان احمد",
        guest_phone="0913763222",
        guest_type=GuestType.INDIVIDUAL,
        customer_id=int(wrong.id),
        adults=1,
        children=0,
    )
    # الحد الأدنى لحقول مطلوبة إن وُجدت — بعض البيئات تتطلب تواريخ
    for attr, val in (
        ("check_in", __import__("datetime").date.today()),
        ("check_out", __import__("datetime").date.today()),
        ("nightly_rate", Decimal("100")),
        ("accommodation_total", Decimal("100")),
        ("discount_amount", Decimal("0")),
    ):
        if hasattr(booking, attr):
            setattr(booking, attr, val)
    db.add(booking)
    db.flush()

    cust = sync_customer_from_hotel_booking(db, booking)
    assert cust is not None
    assert int(cust.id) == int(right.id)
    assert int(booking.customer_id) == int(right.id)

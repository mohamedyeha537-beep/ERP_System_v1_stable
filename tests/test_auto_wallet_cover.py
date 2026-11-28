"""خصم تلقائي من محفظة الشركة والنزيل لتغطية متبقي الحجز."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_auto_wallet_cover_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    auto_cover_booking_wallets,
    create_booking,
    record_payment,
)
from modules.hotel.folio import build_guest_account, clear_folio_cache  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.models import PaymentMethodKind  # noqa: E402
from modules.payments.service import list_hotel_reception_collection_methods  # noqa: E402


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


def test_auto_cover_guest_wallet_clears_due(db) -> None:
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"A{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    guest = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="نزيل رصيد",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("500.000"),
        is_active=True,
    )
    db.add(guest)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name=guest.name,
        guest_phone=guest.phone,
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=int(guest.id),
        user_id=None,
        notify_created=False,
    )
    clear_folio_cache(db)
    due_before = build_guest_account(db, int(booking.id)).amount_due
    assert due_before > Decimal("0.0005")
    applied = auto_cover_booking_wallets(db, booking, user_id=None)
    assert applied > Decimal("0.0005")
    db.refresh(guest)
    clear_folio_cache(db)
    due_after = build_guest_account(db, int(booking.id)).amount_due
    assert due_after <= Decimal("0.0005")
    assert Decimal(str(guest.wallet_balance)) < Decimal("500.000")

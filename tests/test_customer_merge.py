"""دمج عملاء مكررين وإلحاق حجوزات الضيف بحساب الشركة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_customer_merge_{uuid.uuid4().hex[:8]}.db"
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
from modules.customers.merge import (  # noqa: E402
    attach_orphan_bookings_to_company,
    merge_customers,
)
from modules.customers.models import CustomerType  # noqa: E402
from modules.customers.service import create_customer  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    invalidate_hotel_nav_badges()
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


def _room(db) -> HotelRoom:
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("490"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"T{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    return room


def _booking(db, *, customer_id, company_customer_id, guest_name, company_name, room):
    today = date.today()
    booking = HotelBooking(
        reference=uuid.uuid4().hex[:8].upper(),
        room_id=room.id,
        customer_id=customer_id,
        company_customer_id=company_customer_id,
        guest_name=guest_name,
        company_name=company_name,
        guest_type=GuestType.COMPANY if company_customer_id else GuestType.INDIVIDUAL,
        record_kind=RecordKind.BOOKING,
        check_in=today,
        check_out=today + timedelta(days=2),
        adults=1,
        children=0,
        nightly_rate=Decimal("490"),
        accommodation_total=Decimal("980"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.UNPAID,
    )
    db.add(booking)
    db.flush()
    return booking


def test_merge_keeps_chosen_company_name_and_moves_bookings(db):
    keep = create_customer(
        db,
        phone="0911111111",
        name="المشتريات العسكرية",
        customer_type="COMPANY",
        company_name="المشتريات العسكرية",
        business_domain="hotel",
    )
    drop = create_customer(
        db,
        phone="0922222222",
        name="المشتريات",
        customer_type="COMPANY",
        company_name="المشتريات",
        business_domain="hotel",
    )
    drop.wallet_balance = Decimal("150.000")
    room = _room(db)
    booking = _booking(
        db,
        customer_id=drop.id,
        company_customer_id=drop.id,
        guest_name="المشتريات",
        company_name="المشتريات",
        room=room,
    )
    db.flush()

    result = merge_customers(
        db, survivor_id=keep.id, loser_id=drop.id, keep_name_from="survivor"
    )
    db.flush()
    db.refresh(keep)
    db.refresh(drop)
    db.refresh(booking)

    assert result.kept_name == "المشتريات العسكرية"
    assert result.bookings_moved >= 1
    assert keep.wallet_balance == Decimal("150.000")
    assert drop.is_active is False
    assert booking.company_customer_id == keep.id
    assert booking.customer_id == keep.id
    assert booking.company_name == "المشتريات العسكرية"


def test_merge_can_keep_the_other_name(db):
    keep = create_customer(
        db,
        phone="0933333333",
        name="المشتريات",
        customer_type="COMPANY",
        company_name="المشتريات",
        business_domain="hotel",
    )
    drop = create_customer(
        db,
        phone="0944444444",
        name="المشتريات العسكرية",
        customer_type="COMPANY",
        company_name="المشتريات العسكرية",
        business_domain="hotel",
    )
    result = merge_customers(
        db, survivor_id=keep.id, loser_id=drop.id, keep_name_from="loser"
    )
    db.refresh(keep)
    assert result.kept_name == "المشتريات العسكرية"
    assert keep.company_name == "المشتريات العسكرية"


def test_attach_orphan_guest_bookings_to_company(db):
    company = create_customer(
        db,
        phone="0955555555",
        name="المشتريات العسكرية",
        customer_type="COMPANY",
        company_name="المشتريات العسكرية",
        business_domain="hotel",
    )
    room = _room(db)
    booking = _booking(
        db,
        customer_id=company.id,
        company_customer_id=None,
        guest_name="المشتريات",
        company_name=None,
        room=room,
    )
    result = attach_orphan_bookings_to_company(db, company_id=company.id)
    db.refresh(booking)
    assert result.bookings_updated == 1
    assert booking.company_customer_id == company.id
    assert booking.company_name == "المشتريات العسكرية"
    assert booking.guest_type == GuestType.COMPANY

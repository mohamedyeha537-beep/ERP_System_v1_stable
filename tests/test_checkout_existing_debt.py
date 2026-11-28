"""مغادرة مع مستحق مفتوح مسبقاً لا تُرفض."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_checkout_existing_debt_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_debts import create_checkout_debt, debt_remaining  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.booking_service import check_out_booking  # noqa: E402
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


def _checked_in_with_due(db, due: Decimal) -> HotelBooking:
    rt = HotelRoomType(name_ar="ستوديو", base_price=due, is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"X-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"CKD-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل دين مفتوح",
        room_id=room.id,
        check_in=today - timedelta(days=1),
        check_out=today,
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.UNPAID,
        accommodation_total=due,
        nightly_rate=due,
        paid_amount=Decimal("0"),
        adults=1,
    )
    db.add(booking)
    db.flush()
    return booking


def test_create_checkout_debt_reuses_open_row(db) -> None:
    booking = _checked_in_with_due(db, Decimal("548.000"))
    first = create_checkout_debt(db, booking, Decimal("500.000"), note="دين شركة")
    second = create_checkout_debt(db, booking, Decimal("548.000"), note="مغادرة")
    assert second.id == first.id
    assert debt_remaining(second) == Decimal("548.000")
    assert Decimal(str(second.amount)) == Decimal("548.000")


def test_checkout_with_existing_open_debt_and_post_as_debt(db) -> None:
    booking = _checked_in_with_due(db, Decimal("548.000"))
    create_checkout_debt(db, booking, Decimal("548.000"), note="دين مسبق")
    out = check_out_booking(
        db,
        int(booking.id),
        post_as_debt=True,
        actual_departure=date.today(),
    )
    assert out.booking_status == BookingStatus.CHECKED_OUT


def test_checkout_with_existing_open_debt_without_checkbox(db) -> None:
    """مستحق مفتوح يغطي المتبقي → مغادرة حتى بدون تفعيل الخيار."""
    booking = _checked_in_with_due(db, Decimal("548.000"))
    create_checkout_debt(db, booking, Decimal("548.000"), note="دين مسبق")
    out = check_out_booking(
        db,
        int(booking.id),
        post_as_debt=False,
        actual_departure=date.today(),
    )
    assert out.booking_status == BookingStatus.CHECKED_OUT

"""شارة ذمم الحجوزات لا تظهر بعد سداد المتبقي."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_debts_nav_badge_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_debts import debts_nav_badge_count  # noqa: E402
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


def _settled_but_status_unpaid(db) -> HotelBooking:
    """حجز مغادر: حالة الدفع لم تُحدَّث لكن الفوليو مسدّد بالكامل."""
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"D-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    total = Decimal("200.000")
    booking = HotelBooking(
        reference=f"DBT-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل مسدّد",
        room_id=room.id,
        check_in=today - timedelta(days=2),
        check_out=today,
        adults=1,
        children=0,
        accommodation_total=total,
        discount_amount=Decimal("0"),
        paid_amount=total,
        booking_status=BookingStatus.CHECKED_OUT,
        payment_status=BookingPaymentStatus.UNPAID,
    )
    db.add(booking)
    db.flush()
    return booking


def test_debts_badge_hidden_when_folio_settled_but_status_stale(db) -> None:
    _settled_but_status_unpaid(db)
    _settled_but_status_unpaid(db)
    assert debts_nav_badge_count(db) == 0

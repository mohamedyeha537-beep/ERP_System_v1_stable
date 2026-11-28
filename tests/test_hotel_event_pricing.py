"""تسعير أحداث الفندق — حدود قبل/داخل/بعد، تداخل، إعادة تسعير، خصم ثابت."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_event_pricing_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    HotelAuditLog,
    HotelBooking,
)
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.event_pricing import (  # noqa: E402
    reprice_open_stays_for_event,
    save_pricing_event,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.booking_models import HotelRoomType  # noqa: E402
from modules.hotel.pricing import nightly_rate_for_date  # noqa: E402
from modules.hotel.stay_rate_slices import (  # noqa: E402
    expand_slices_to_night_rates,
    parse_stay_rate_slices,
    slices_total,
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


def _room_type(db, *, price: str = "100.000") -> HotelRoomType:
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal(price),
        is_active=True,
        property_id=1,
    )
    db.add(rt)
    db.flush()
    return rt


def _room(db, rt: HotelRoomType, *, nightly: str | None = None) -> HotelRoom:
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        nightly_price=Decimal(nightly) if nightly else None,
        is_active=True,
    )
    db.add(room)
    db.flush()
    return room


def _event(
    db,
    *,
    name: str,
    d0: date,
    d1: date,
    room_type_id: int,
    price: str,
    mode: str = "fixed",
    active: bool = True,
):
    event, _ = save_pricing_event(
        db,
        event_id=None,
        name_ar=name,
        date_from=d0,
        date_to=d1,
        is_active=active,
        notes=None,
        rates=[
            {
                "room_type_id": room_type_id,
                "price_mode": mode,
                "price_value": price,
            }
        ],
        reprice_open=False,
    )
    db.flush()
    return event


def test_nightly_rate_inside_event(db) -> None:
    rt = _room_type(db, price="100.000")
    today = date.today()
    _event(db, name="E1", d0=today, d1=today + timedelta(days=5), room_type_id=rt.id, price="250.000")
    assert nightly_rate_for_date(db, room_type_id=rt.id, night=today) == Decimal("250.000")
    assert nightly_rate_for_date(
        db, room_type_id=rt.id, night=today + timedelta(days=2)
    ) == Decimal("250.000")


def test_nightly_rate_before_and_after_event(db) -> None:
    rt = _room_type(db, price="100.000")
    today = date.today()
    start = today + timedelta(days=3)
    end = today + timedelta(days=6)
    _event(db, name="E2", d0=start, d1=end, room_type_id=rt.id, price="300.000")
    assert nightly_rate_for_date(db, room_type_id=rt.id, night=today) == Decimal("100.000")
    assert nightly_rate_for_date(db, room_type_id=rt.id, night=start) == Decimal("300.000")
    assert nightly_rate_for_date(
        db, room_type_id=rt.id, night=end + timedelta(days=1)
    ) == Decimal("100.000")


def test_overlapping_events_highest_wins(db) -> None:
    rt = _room_type(db, price="100.000")
    today = date.today()
    _event(db, name="Low", d0=today, d1=today + timedelta(days=4), room_type_id=rt.id, price="200.000")
    _event(db, name="High", d0=today, d1=today + timedelta(days=2), room_type_id=rt.id, price="400.000")
    assert nightly_rate_for_date(db, room_type_id=rt.id, night=today) == Decimal("400.000")
    assert nightly_rate_for_date(
        db, room_type_id=rt.id, night=today + timedelta(days=3)
    ) == Decimal("200.000")


def test_new_booking_builds_per_night_slices(db) -> None:
    rt = _room_type(db, price="100.000")
    room = _room(db, rt)
    today = date.today()
    _event(
        db,
        name="Mid",
        d0=today + timedelta(days=2),
        d1=today + timedelta(days=4),
        room_type_id=rt.id,
        price="200.000",
    )
    booking = create_booking(
        db,
        guest_name="Guest",
        guest_phone="0911111111",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=5),
        room_type_id=rt.id,
        room_id=room.id,
        guest_type=GuestType.INDIVIDUAL,
    )
    parts = parse_stay_rate_slices(booking.stay_rate_slices)
    rates = expand_slices_to_night_rates(parts, 5)
    # nights 0,1 = 100; 2,3,4 = 200 (event covers days 2,3,4 inclusive = 3 nights)
    assert rates == [
        Decimal("100.000"),
        Decimal("100.000"),
        Decimal("200.000"),
        Decimal("200.000"),
        Decimal("200.000"),
    ]
    assert booking.accommodation_total == slices_total(parts)


def test_reprice_open_stay_keeps_pre_event_nights_and_discount(db) -> None:
    rt = _room_type(db, price="100.000")
    room = _room(db, rt)
    today = date.today()
    booking = create_booking(
        db,
        guest_name="Stay",
        guest_phone="0922222222",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=6),
        room_type_id=rt.id,
        room_id=room.id,
        guest_type=GuestType.INDIVIDUAL,
        discount_amount=Decimal("50.000"),
    )
    booking.booking_status = BookingStatus.CHECKED_IN
    db.flush()
    assert booking.accommodation_total == Decimal("600.000")
    discount_before = Decimal(str(booking.discount_amount))

    event, _ = save_pricing_event(
        db,
        event_id=None,
        name_ar="Late event",
        date_from=today + timedelta(days=3),
        date_to=today + timedelta(days=10),
        is_active=True,
        notes=None,
        rates=[
            {
                "room_type_id": rt.id,
                "price_mode": "fixed",
                "price_value": "250.000",
            }
        ],
        reprice_open=True,
    )
    db.flush()
    db.refresh(booking)

    parts = parse_stay_rate_slices(booking.stay_rate_slices)
    rates = expand_slices_to_night_rates(parts, 6)
    assert rates[:3] == [Decimal("100.000")] * 3
    assert rates[3:] == [Decimal("250.000")] * 3
    assert Decimal(str(booking.discount_amount)) == discount_before
    assert booking.accommodation_total == Decimal("1050.000")

    audit = db.scalar(
        select(HotelAuditLog).where(
            HotelAuditLog.entity_type == "booking",
            HotelAuditLog.entity_id == booking.id,
            HotelAuditLog.action == "event_reprice",
        )
    )
    assert audit is not None
    assert event.id is not None


def test_percent_event_applies_to_manual_room(db) -> None:
    rt = _room_type(db, price="100.000")
    room = HotelRoom(
        number=f"M{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        nightly_price=Decimal("180.000"),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    _event(
        db,
        name="Pct",
        d0=today,
        d1=today + timedelta(days=2),
        room_type_id=rt.id,
        price="150",
        mode="percent",
    )
    rate = nightly_rate_for_date(
        db,
        room_type_id=rt.id,
        night=today,
        room_nightly=Decimal("180.000"),
    )
    assert rate == Decimal("270.000")  # 180 * 1.5


def test_fixed_event_applies_to_manual_room_on_reprice(db) -> None:
    rt = _room_type(db, price="100.000")
    room = HotelRoom(
        number=f"F{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        nightly_price=Decimal("180.000"),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_name="Manual",
        guest_phone="0933333333",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=4),
        room_type_id=rt.id,
        room_id=room.id,
        guest_type=GuestType.INDIVIDUAL,
    )
    booking.booking_status = BookingStatus.CONFIRMED
    db.flush()

    event, _ = save_pricing_event(
        db,
        event_id=None,
        name_ar="Fixed apply",
        date_from=today,
        date_to=today + timedelta(days=5),
        is_active=True,
        notes=None,
        rates=[
            {
                "room_type_id": rt.id,
                "price_mode": "fixed",
                "price_value": "500.000",
            }
        ],
        reprice_open=False,
    )
    summary = reprice_open_stays_for_event(db, event)
    db.flush()
    db.refresh(booking)
    assert summary["repriced"] >= 1
    assert Decimal(str(booking.accommodation_total)) == Decimal("2000.000")
    rates = expand_slices_to_night_rates(
        parse_stay_rate_slices(booking.stay_rate_slices), 4
    )
    assert rates == [Decimal("500.000")] * 4

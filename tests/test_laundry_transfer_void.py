"""نقل وحذف فاتورة مغسلة من شقة خاطئة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_laundry_move_void_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelBookingService,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.laundry_models import HotelLaundryItem  # noqa: E402
from modules.hotel.laundry_service import (  # noqa: E402
    LaundryError,
    charge_laundry_to_room,
    transfer_laundry_invoice,
    void_laundry_invoice,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.sales.models import Sale, SaleStatus  # noqa: E402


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


def _room_booking(db, number: str) -> tuple[HotelRoom, HotelBooking]:
    rt = db.query(HotelRoomType).first()
    if rt is None:
        rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("100"), is_active=True)
        db.add(rt)
        db.flush()
    room = HotelRoom(
        number=number,
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar=f"شقة {number}",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"LM-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name=f"نزيل {number}",
        room_id=room.id,
        check_in=today,
        check_out=today + timedelta(days=2),
        adults=1,
        children=0,
        accommodation_total=Decimal("200"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("0"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.UNPAID,
    )
    db.add(booking)
    db.flush()
    return room, booking


def _laundry_item(db) -> HotelLaundryItem:
    item = HotelLaundryItem(
        name_ar=f"قميص-{uuid.uuid4().hex[:4]}",
        price_wash=Decimal("10"),
        price_press=Decimal("5"),
        price_wash_press=Decimal("14"),
        is_active=True,
        sort_order=1,
    )
    db.add(item)
    db.flush()
    return item


def test_transfer_laundry_invoice_between_rooms(db):
    room_a, booking_a = _room_booking(db, f"A{uuid.uuid4().hex[:3]}")
    room_b, booking_b = _room_booking(db, f"B{uuid.uuid4().hex[:3]}")
    item = _laundry_item(db)
    sale = charge_laundry_to_room(
        db,
        room_id=room_a.id,
        lines=[{"item_id": item.id, "option": "wash", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    svc = db.query(HotelBookingService).filter_by(sale_id=sale.id).one()
    assert svc.booking_id == booking_a.id
    # محاكاة تحميل علاقة services (delete-orphan) كما في صفحة الحجز
    _ = list(booking_a.services)

    transfer_laundry_invoice(db, svc.id, target_room_id=room_b.id, reason="شقة خاطئة")
    db.flush()
    moved = db.get(HotelBookingService, svc.id)
    assert moved is not None, "البند حُذف بالخطأ بسبب delete-orphan"
    assert moved.booking_id == booking_b.id
    sale2 = db.get(Sale, sale.id)
    assert sale2.booking_id == booking_b.id
    assert db.query(HotelBookingService).filter_by(booking_id=booking_a.id, sale_id=sale.id).count() == 0
    assert db.query(HotelBookingService).filter_by(booking_id=booking_b.id, sale_id=sale.id).count() == 1


def test_void_laundry_invoice(db):
    room, booking = _room_booking(db, f"V{uuid.uuid4().hex[:3]}")
    item = _laundry_item(db)
    sale = charge_laundry_to_room(
        db,
        room_id=room.id,
        lines=[{"item_id": item.id, "option": "wash", "quantity": 2}],
        user_id=None,
    )
    db.flush()
    svc = db.query(HotelBookingService).filter_by(sale_id=sale.id).one()
    sid = svc.id
    void_laundry_invoice(db, sid, reason="طلب بالخطأ")
    db.flush()
    assert db.get(HotelBookingService, sid) is None
    sale2 = db.get(Sale, sale.id)
    assert sale2.status == SaleStatus.CANCELLED
    assert sale2.booking_id is None


def test_void_requires_reason(db):
    room, _ = _room_booking(db, f"R{uuid.uuid4().hex[:3]}")
    item = _laundry_item(db)
    sale = charge_laundry_to_room(
        db,
        room_id=room.id,
        lines=[{"item_id": item.id, "option": "press", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    svc = db.query(HotelBookingService).filter_by(sale_id=sale.id).one()
    with pytest.raises(LaundryError, match="سبب"):
        void_laundry_invoice(db, svc.id, reason="ab")

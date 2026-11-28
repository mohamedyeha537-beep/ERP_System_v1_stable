"""نقل وحذف فاتورة مطعم من شقة خاطئة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_rest_move_void_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelBookingService,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.models import HotelRoom, RoomCharge  # noqa: E402
from modules.hotel.room_charge_admin import (  # noqa: E402
    RoomChargeAdminError,
    transfer_restaurant_room_charge,
    void_restaurant_room_charge,
)
from modules.hotel.service import open_room_charge  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleLine, SaleStatus  # noqa: E402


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
        reference=f"RM-{uuid.uuid4().hex[:8]}",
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


def _restaurant_room_sale(db, room: HotelRoom, booking: HotelBooking) -> tuple[Sale, RoomCharge]:
    product = Product(
        name_ar=f"وجبة-{uuid.uuid4().hex[:4]}",
        unit="طبق",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("25.000"),
        is_active=True,
    )
    db.add(product)
    db.flush()
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal("25.000"),
        booking_id=int(booking.id),
    )
    db.add(sale)
    db.flush()
    db.add(
        SaleLine(
            sale_id=int(sale.id),
            product_id=int(product.id),
            quantity=Decimal("1"),
            unit_price=Decimal("25.000"),
            line_total=Decimal("25.000"),
        )
    )
    db.flush()
    rc = open_room_charge(
        db,
        sale_id=int(sale.id),
        room_id=int(room.id),
        guest_name=booking.guest_name,
        note="اختبار مطعم",
        user_id=None,
        booking_id=int(booking.id),
    )
    db.flush()
    return sale, rc


def test_transfer_restaurant_invoice_between_rooms(db):
    room_a, booking_a = _room_booking(db, f"A{uuid.uuid4().hex[:3]}")
    room_b, booking_b = _room_booking(db, f"B{uuid.uuid4().hex[:3]}")
    sale, rc = _restaurant_room_sale(db, room_a, booking_a)
    assert rc.booking_id == booking_a.id
    assert int(sale.booking_id) == booking_a.id

    # محاكاة تحميل علاقة services (delete-orphan) إن وُجدت
    _ = list(booking_a.services)

    transfer_restaurant_room_charge(
        db, charge_id=int(rc.id), target_room_id=int(room_b.id), reason="شقة خاطئة"
    )
    db.flush()

    moved = db.get(RoomCharge, rc.id)
    assert moved is not None
    assert moved.booking_id == booking_b.id
    assert moved.room_id == room_b.id
    assert not moved.is_settled
    sale2 = db.get(Sale, sale.id)
    assert sale2.booking_id == booking_b.id
    assert sale2.status == SaleStatus.COMPLETED

    # لا يُحذف أي بند خدمة مرتبط بالفاتورة
    for svc in db.query(HotelBookingService).filter_by(sale_id=sale.id).all():
        assert svc.booking_id == booking_b.id


def test_void_restaurant_invoice(db):
    room, booking = _room_booking(db, f"V{uuid.uuid4().hex[:3]}")
    sale, rc = _restaurant_room_sale(db, room, booking)
    cid = int(rc.id)
    void_restaurant_room_charge(db, charge_id=cid, reason="طلب بالخطأ")
    db.flush()
    sale2 = db.get(Sale, sale.id)
    assert sale2.status == SaleStatus.CANCELLED
    assert sale2.booking_id is None
    rc2 = db.get(RoomCharge, cid)
    assert rc2 is not None
    assert rc2.booking_id is None
    assert rc2.is_settled


def test_void_requires_reason(db):
    room, booking = _room_booking(db, f"R{uuid.uuid4().hex[:3]}")
    _, rc = _restaurant_room_sale(db, room, booking)
    with pytest.raises(RoomChargeAdminError, match="سبب"):
        void_restaurant_room_charge(db, charge_id=int(rc.id), reason="اب")

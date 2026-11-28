"""حالات طلب المغسلة — تم الاستلام افتراضياً عند الإنشاء."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_laundry_status_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.laundry_models import (  # noqa: E402
    LAUNDRY_STATUS_IN_PROGRESS,
    LAUNDRY_STATUS_READY,
    LAUNDRY_STATUS_RECEIVED,
)
from modules.hotel.laundry_service import (  # noqa: E402
    charge_laundry_to_room,
    list_laundry_orders,
    save_laundry_item,
    set_laundry_order_status,
)
from modules.hotel.models import HotelRoom  # noqa: E402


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


def _room_and_booking(db):
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"L-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"LN-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل مغسلة",
        room_id=room.id,
        check_in=today,
        check_out=today + timedelta(days=2),
        adults=1,
        children=0,
        accommodation_total=Decimal("200.000"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("200.000"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.FULLY_PAID,
    )
    db.add(booking)
    db.flush()
    item = save_laundry_item(
        db,
        name_ar="قميص اختبار",
        price_wash=Decimal("8.000"),
        price_press=Decimal("5.000"),
        price_wash_press=Decimal("12.000"),
    )
    db.flush()
    return room, item


def test_new_laundry_order_starts_as_received(db) -> None:
    room, item = _room_and_booking(db)
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 2}],
        user_id=None,
    )
    db.flush()
    rows = list_laundry_orders(db, status=LAUNDRY_STATUS_RECEIVED)
    assert rows
    assert any(r.sale_id == int(sale.id) for r in rows)
    match = next(r for r in rows if r.sale_id == int(sale.id))
    assert match.status == LAUNDRY_STATUS_RECEIVED
    assert match.pieces >= 2

    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    moved = list_laundry_orders(db, status=LAUNDRY_STATUS_IN_PROGRESS)
    assert any(r.service_id == match.service_id for r in moved)

    # الرجوع للحالة السابقة عند الخطأ
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_RECEIVED)
    db.flush()
    back = list_laundry_orders(db, status=LAUNDRY_STATUS_RECEIVED)
    assert any(r.service_id == match.service_id for r in back)


def test_laundry_status_change_notifies_guest(db, monkeypatch) -> None:
    from sqlalchemy import select

    room, item = _room_and_booking(db)
    booking = db.scalar(select(HotelBooking).where(HotelBooking.room_id == int(room.id)))
    assert booking is not None
    booking.guest_phone = "0910000000"
    db.flush()
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    match = next(
        r for r in list_laundry_orders(db, status=LAUNDRY_STATUS_RECEIVED) if r.sale_id == int(sale.id)
    )

    calls: list[dict] = []

    def _fake_emit(db_arg, booking_arg, **kwargs):
        calls.append({"booking_id": booking_arg.id, **kwargs})

    monkeypatch.setattr(
        "modules.notifications.hotel_hooks.emit_laundry_order_status",
        _fake_emit,
    )
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    assert len(calls) == 1
    assert calls[0]["status"] == LAUNDRY_STATUS_IN_PROGRESS
    assert calls[0]["service_id"] == match.service_id

    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_READY)
    assert len(calls) == 2
    assert calls[1]["status"] == LAUNDRY_STATUS_READY

    # نفس الحالة لا ترسل مرة أخرى
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_READY)
    assert len(calls) == 2

    # الرجوع يرسل أيضاً
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    assert len(calls) == 3
    assert calls[2]["status"] == LAUNDRY_STATUS_IN_PROGRESS


def test_laundry_pos_tabs_render():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        client.get("/auth/login")
        client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        r = client.get("/laundry")
        assert r.status_code == 200
        assert "طلب جديد" in r.text
        assert "طلبات سابقة" in r.text
        assert "room-select" in r.text
        assert "lp-sticky" in r.text
        assert "data-lp-tab" in r.text
        assert "item-search" not in r.text
        assert "loop.first" not in r.text  # no accidental template leak
        # لا اختيار غرفة افتراضي
        assert 'value="">— اختر الشقة —</option>' in r.text.replace("\n", "") or "— اختر الشقة —" in r.text
        orders = client.get("/laundry?tab=orders&status=RECEIVED")
        assert orders.status_code == 200
        assert "تم الاستلام" in orders.text
        assert "قيد التنفيذ" in orders.text
        assert "جاهزة" in orders.text
        assert "تم التسليم" in orders.text
        assert "lp-status-bar" in orders.text
        assert "lp-order__status-steps" in orders.text
        assert "لا توجد طلبات في حالة «تم الاستلام»" in orders.text
        assert 'data-lp-panel="orders"' in orders.text
        assert "is-active" in orders.text
    _fresh_db()

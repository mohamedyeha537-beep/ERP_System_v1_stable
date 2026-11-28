"""مطالبات واتساب: مسكّن + دين حقيقي فقط — لا بعد المغادرة ولا لإفطار الفندق."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_claim_checked_in_{uuid.uuid4().hex[:8]}.db"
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
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
)
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.folio import claimable_whatsapp_due  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType, RoomCharge  # noqa: E402
from modules.messaging.models import MessageOutbox, MessageOutboxStatus  # noqa: E402
from modules.messaging.outbox import cancel_pending_claims_for_booking  # noqa: E402
from modules.notifications.hotel_hooks import emit_hotel_balance_claim  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleStatus  # noqa: E402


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


def _stay(db, *, paid: str, accommodation: str = "200"):
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
        property_id=1,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل مطالبة",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    booking.booking_status = BookingStatus.CHECKED_IN
    booking.payment_status = (
        BookingPaymentStatus.FULLY_PAID
        if Decimal(paid) >= Decimal(accommodation)
        else BookingPaymentStatus.PARTIALLY_PAID
    )
    booking.accommodation_total = Decimal(accommodation)
    booking.paid_amount = Decimal(paid)
    db.flush()
    return booking, room, uid


def test_hotel_breakfast_not_claimable_while_checked_in(db):
    booking, room, uid = _stay(db, paid="200", accommodation="200")
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal("20.000"),
        booking_id=int(booking.id),
        created_by_id=uid,
    )
    db.add(sale)
    db.flush()
    db.add(
        RoomCharge(
            sale_id=int(sale.id),
            room_id=int(room.id),
            booking_id=int(booking.id),
            is_settled=False,
            service_code="BREAKFAST",
            folio_side="HOTEL",
            guest_amount=Decimal("0"),
            company_amount=Decimal("0"),
        )
    )
    db.flush()
    assert claimable_whatsapp_due(db, booking) == Decimal("0.000")
    with patch(
        "modules.notifications.service.NotificationService.emit_event"
    ) as mock_emit:
        ok, err = emit_hotel_balance_claim(db, booking, immediate=True)
        assert ok is False
        assert "مستحق" in err or "خالص" in err
        mock_emit.assert_not_called()


def test_guest_debt_claimable_while_checked_in(db):
    booking, _room, _uid = _stay(db, paid="50", accommodation="200")
    due = claimable_whatsapp_due(db, booking)
    assert due == Decimal("150.000")
    with patch(
        "modules.notifications.service.NotificationService.emit_event",
        return_value=1,
    ) as mock_emit:
        ok, _err = emit_hotel_balance_claim(db, booking, immediate=False)
        assert ok is True
        mock_emit.assert_called_once()


def test_checked_out_not_claimable_even_with_debt(db):
    booking, _room, _uid = _stay(db, paid="0", accommodation="200")
    booking.booking_status = BookingStatus.CHECKED_OUT
    db.flush()
    assert claimable_whatsapp_due(db, booking) == Decimal("0.000")
    with patch(
        "modules.notifications.service.NotificationService.emit_event"
    ) as mock_emit:
        ok, err = emit_hotel_balance_claim(db, booking, immediate=True)
        assert ok is False
        assert "مغادر" in err or "غير نشط" in err
        mock_emit.assert_not_called()


def test_checkout_cancels_pending_claim_outbox(db):
    booking, _room, _uid = _stay(db, paid="0", accommodation="200")
    row = MessageOutbox(
        phone="0911111111",
        channel="whatsapp",
        event_type="hotel.balance_claim",
        body="مطالبة اختبار",
        status=MessageOutboxStatus.PENDING.value,
        meta_json=f'{{"booking_id": {int(booking.id)}}}',
    )
    db.add(row)
    db.flush()
    cancel_pending_claims_for_booking(db, int(booking.id))
    db.refresh(row)
    assert row.status == MessageOutboxStatus.CANCELLED.value

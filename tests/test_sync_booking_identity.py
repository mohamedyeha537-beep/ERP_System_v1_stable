"""هوية الحجز عند المزامنة: المرجع لا رقم الصف، والمدفوع لا ينخفض دون الإيصالات."""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_sync_booking_identity_{uuid.uuid4().hex[:8]}.db"


def _apply_sync_env() -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    os.environ["SECRET_KEY"] = "test-secret-key-32-characters-long"
    os.environ["DEFAULT_ADMIN_USERNAME"] = "admin"
    os.environ["DEFAULT_ADMIN_PASSWORD"] = "admin123"
    os.environ["SYNC_ENABLED"] = "true"
    os.environ["SYNC_SITE_ID"] = "site-test"
    os.environ["ONLINE_SYNC_API_KEY"] = "sync-key-123"
    os.environ.setdefault("SYNC_PULL_ENABLED", "true")


_apply_sync_env()

from app.main import create_app
from infra.config import get_settings
from infra.db import reset_engine


def _fresh_db() -> None:
    _apply_sync_env()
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
def client():
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def test_incoming_booking_id_collision_does_not_overwrite_other_reference(client: TestClient) -> None:
    """رقم صف بعيد مطابق لحجز محلي بمرجع مختلف لا يكتب فوق الحجز المحلي."""
    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent, SyncRecordMap
    from modules.sync.service import apply_remote_event
    from sqlalchemy import select

    Session = get_session_factory()
    db = Session()
    try:
        room_local = HotelRoom(
            number="102-id",
            nightly_price=390,
            physical_status=RoomPhysicalStatus.AVAILABLE,
            is_active=True,
        )
        room_remote = HotelRoom(
            number="103-id",
            nightly_price=390,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add_all([room_local, room_remote])
        db.flush()
        local = HotelBooking(
            reference="LOCAL102",
            room_id=room_local.id,
            guest_name="نزيل 102",
            booking_status=BookingStatus.CHECKED_OUT,
            check_in=date(2026, 12, 20),
            check_out=date(2026, 12, 21),
            nightly_rate=Decimal("390.000"),
            accommodation_total=Decimal("390.000"),
            paid_amount=Decimal("406.000"),
            updated_at=datetime(2026, 12, 21, 7, 17, tzinfo=timezone.utc),
        )
        db.add(local)
        db.commit()
        local_id = int(local.id)

        incoming = SyncIncomingEvent(
            event_id="collide-booking-id-1",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(local_id),
            payload_json=json.dumps(
                {
                    "id": local_id,
                    "reference": "REMOTE103",
                    "room_id": room_remote.id,
                    "guest_name": "نزيل 103",
                    "booking_status": "CHECKED_IN",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-23",
                    "nightly_rate": "390.000",
                    "accommodation_total": "1170.000",
                    "paid_amount": "390.000",
                    "updated_at": "2026-12-22T13:04:16+00:00",
                },
                ensure_ascii=False,
            ),
            source_updated_at=datetime(2026, 12, 22, 13, 4, 16, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, incoming)
        db.commit()
        assert ok is True, msg

        kept = db.get(HotelBooking, local_id)
        assert kept is not None
        assert kept.reference == "LOCAL102"
        assert kept.guest_name == "نزيل 102"
        assert kept.paid_amount == Decimal("406.000")
        assert kept.booking_status == BookingStatus.CHECKED_OUT

        imported = db.scalar(select(HotelBooking).where(HotelBooking.reference == "REMOTE103"))
        assert imported is not None
        assert imported.id != local_id
        assert imported.guest_name == "نزيل 103"
        mapped = db.scalar(
            select(SyncRecordMap).where(
                SyncRecordMap.table_name == "hotel_bookings",
                SyncRecordMap.remote_record_id == str(local_id),
            )
        )
        assert mapped is not None
        assert str(mapped.local_record_id) == str(imported.id)
    finally:
        db.close()


def test_newer_remote_booking_does_not_drop_paid_below_local_receipts(client: TestClient) -> None:
    """لقطة أحدث بلا إيصال القبض المحلي لا تخفّض مدفوع الحجز."""
    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking, HotelBookingPayment
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="103-pay",
            nightly_price=390,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference="PAY103",
            room_id=room.id,
            guest_name="نزيل دفع ثلاث ليال",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 12, 20),
            check_out=date(2026, 12, 23),
            nightly_rate=Decimal("390.000"),
            accommodation_total=Decimal("1170.000"),
            paid_amount=Decimal("1170.000"),
            updated_at=datetime(2026, 12, 22, 15, 12, tzinfo=timezone.utc),
        )
        db.add(booking)
        db.flush()
        db.add(
            HotelBookingPayment(
                booking_id=booking.id,
                amount=Decimal("390.000"),
                is_deposit=True,
            )
        )
        db.add(
            HotelBookingPayment(
                booking_id=booking.id,
                amount=Decimal("780.000"),
                is_deposit=False,
            )
        )
        db.commit()
        bid = int(booking.id)

        remote = SyncIncomingEvent(
            event_id="newer-remote-paid-drop",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(bid),
            payload_json=json.dumps(
                {
                    "id": bid,
                    "reference": "PAY103",
                    "room_id": room.id,
                    "guest_name": "نزيل دفع ثلاث ليال",
                    "booking_status": "CHECKED_IN",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-24",
                    "nightly_rate": "390.000",
                    "accommodation_total": "1560.000",
                    "paid_amount": "390.000",
                    "updated_at": "2026-12-25T13:02:04+00:00",
                },
                ensure_ascii=False,
            ),
            source_updated_at=datetime(2026, 12, 25, 13, 2, 4, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        db.commit()
        assert ok is True, msg
        assert "applied" in msg.lower()
        db.refresh(booking)
        assert booking.check_out == date(2026, 12, 24)
        assert booking.accommodation_total == Decimal("1560.000")
        assert booking.paid_amount == Decimal("1170.000")
    finally:
        db.close()

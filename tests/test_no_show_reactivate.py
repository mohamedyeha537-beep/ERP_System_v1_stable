"""No Show تلقائي لا يمس الحجوزات المدفوعة + إعادة تسكين."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_no_show_guard_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.cancellation_flow import (  # noqa: E402
    list_due_auto_no_show,
    mark_no_show,
    reactivate_no_show_as_checked_in,
    reclassify_no_show_as_cancelled,
)
from modules.hotel.folio import build_guest_account  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402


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


def _make_booking(db, *, paid: bool, past_arrival: bool = True):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"N{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    cin = today - timedelta(days=1) if past_arrival else today
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل اختبار",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=cin,
        check_out=cin + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        user_id=None,
        notify_created=False,
    )
    booking.booking_status = BookingStatus.CONFIRMED
    if paid:
        booking.paid_amount = Decimal(str(booking.accommodation_total or 200))
    else:
        booking.paid_amount = Decimal("0")
    db.flush()
    return booking, room


def test_auto_no_show_skips_paid_booking(db) -> None:
    set_setting(db, "hotel_auto_no_show_enabled", "1")
    unpaid, _r1 = _make_booking(db, paid=False)
    paid, _r2 = _make_booking(db, paid=True)
    due = list_due_auto_no_show(db)
    ids = {int(b.id) for b in due}
    assert unpaid.id in ids
    assert paid.id not in ids


def test_reactivate_no_show_to_checked_in(db) -> None:
    b, room = _make_booking(db, paid=True, past_arrival=False)
    mark_no_show(db, int(b.id), automatic=True, reason="اختبار")
    db.refresh(b)
    assert b.booking_status == BookingStatus.NO_SHOW
    new_out = date.today() + timedelta(days=3)
    reactivate_no_show_as_checked_in(
        db, int(b.id), user_id=None, new_check_out=new_out
    )
    db.refresh(b)
    db.refresh(room)
    assert b.booking_status == BookingStatus.CHECKED_IN
    assert b.check_out == new_out
    assert room.physical_status.value == "OCCUPIED" or str(room.physical_status) == "OCCUPIED"


def test_reactivate_same_day_one_night_allowed(db) -> None:
    """حجز ليلة واحدة (وصول = مغادرة) لا يُرفض عند إعادة التسكين."""
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"N{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    total = Decimal("390.000")
    b = HotelBooking(
        reference=f"NS1-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل يوم واحد",
        room_id=int(room.id),
        check_in=today,
        check_out=today,
        booking_status=BookingStatus.CONFIRMED,
        accommodation_total=total,
        nightly_rate=total,
        paid_amount=total,
        adults=1,
    )
    db.add(b)
    db.flush()
    mark_no_show(db, int(b.id), automatic=True, reason="اختبار يوم واحد")
    db.refresh(b)
    assert b.booking_status == BookingStatus.NO_SHOW
    reactivate_no_show_as_checked_in(
        db, int(b.id), user_id=None, new_check_out=today
    )
    db.refresh(b)
    db.refresh(room)
    assert b.booking_status == BookingStatus.CHECKED_IN
    assert b.check_out == today


def test_reclassify_no_show_to_cancelled_creates_credit(db) -> None:
    b, _room = _make_booking(db, paid=True, past_arrival=True)
    mark_no_show(db, int(b.id), automatic=True, reason="اختبار")
    db.refresh(b)
    assert b.booking_status == BookingStatus.NO_SHOW
    reclassify_no_show_as_cancelled(
        db, int(b.id), reason="أُلغي وأُرجع المبلغ", full_refund=True
    )
    db.refresh(b)
    assert b.booking_status == BookingStatus.CANCELLED
    acct = build_guest_account(db, int(b.id))
    assert acct.amount_credit >= Decimal("0.001")

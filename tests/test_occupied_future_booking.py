"""حجز مسبق على شقة مشغولة بعد انتهاء الإقامة الحالية — بدون تداخل."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_occupied_future_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.availability import (  # noqa: E402
    available_rooms_for_type,
    has_room_conflict,
    room_allows_date_booking,
    room_rentability_on_date,
)
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    RoomPhysicalStatus,
)
from modules.hotel.booking_service import (  # noqa: E402
    BookingError,
    check_in_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402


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


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("390.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    return rt, room


def _pay_confirm_checkin(db, booking, uid: int) -> None:
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=booking.accommodation_total,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    check_in_booking(
        db, int(booking.id), room_id=int(booking.room_id), user_id=uid
    )
    db.flush()


def test_occupied_room_allows_future_booking_after_stay(db):
    rt, room = _room(db)
    uid = _uid(db)
    today = date.today()
    stay_out = today + timedelta(days=3)

    current = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل حالي",
        guest_phone="0501111111",
        guest_email=None,
        check_in=today,
        check_out=stay_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm_checkin(db, current, uid)
    db.refresh(room)
    assert room.physical_status == RoomPhysicalStatus.OCCUPIED
    assert room_allows_date_booking(room)

    future_in = stay_out
    future_out = stay_out + timedelta(days=2)
    assert not has_room_conflict(
        db, room_id=int(room.id), check_in=future_in, check_out=future_out
    )
    avail = available_rooms_for_type(
        db, room_type_id=int(rt.id), check_in=future_in, check_out=future_out
    )
    assert any(r.id == room.id for r in avail)

    ok, label, key, _b, _u = room_rentability_on_date(db, room, future_in)
    assert ok is True
    assert key == "available"

    future = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="حجز مستقبلي",
        guest_phone="0502222222",
        guest_email=None,
        check_in=future_in,
        check_out=future_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    assert future.id != current.id
    assert future.booking_status == BookingStatus.PENDING


def test_occupied_room_blocks_overlap_with_current_stay(db):
    rt, room = _room(db)
    uid = _uid(db)
    today = date.today()
    stay_out = today + timedelta(days=5)

    current = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل",
        guest_phone="0503333333",
        guest_email=None,
        check_in=today,
        check_out=stay_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm_checkin(db, current, uid)

    with pytest.raises(BookingError, match="متداخل"):
        create_booking(
            db,
            guest_type=GuestType.INDIVIDUAL,
            guest_name="تداخل",
            guest_phone="0504444444",
            guest_email=None,
            check_in=today + timedelta(days=1),
            check_out=today + timedelta(days=2),
            room_type_id=int(rt.id),
            room_id=int(room.id),
            user_id=uid,
            notify_created=False,
        )

    ok, _label, key, booking, _u = room_rentability_on_date(
        db, room, today + timedelta(days=1)
    )
    assert ok is False
    assert key == "occupied"
    assert booking is not None and booking.id == current.id


def test_occupied_with_future_confirmed_not_in_available_view(db) -> None:
    """شقة مسكونة + حجز مؤكد بعد المغادرة: تُعلَّم list_in_available لكن لا تظهر في فلتر «المتاحة»."""
    from modules.hotel.dashboard import (
        build_front_desk_summary,
        build_room_dashboard,
        filter_dashboard_by_view,
    )

    uid = _uid(db)
    rt, room = _room(db)
    today = date.today()
    stay_out = today + timedelta(days=2)
    future_in = stay_out + timedelta(days=1)
    future_out = future_in + timedelta(days=3)

    current = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل حالي",
        guest_phone="0501111111",
        guest_email=None,
        check_in=today,
        check_out=stay_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm_checkin(db, current, uid)

    future = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل قادم",
        guest_phone="0502222222",
        guest_email=None,
        check_in=future_in,
        check_out=future_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(future.id),
        amount=future.accommodation_total,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(future.id), user_id=uid)
    db.flush()

    _ok, _lab, key, _b, upcoming = room_rentability_on_date(db, room, today)
    assert key == "occupied"
    assert upcoming is not None and int(upcoming.id) == int(future.id)

    cards, counts = build_room_dashboard(db, day=today)
    card = next(c for c in cards if c.room_id == room.id)
    assert card.list_in_available is True
    assert card.rentable_from == stay_out
    assert card.upcoming_booking_id == int(future.id)
    assert card.status_key == "occupied"

    summary = build_front_desk_summary(db, cards=cards, counts=counts, day=today)
    filtered, _s, _l = filter_dashboard_by_view(cards, summary, "available")
    assert all(c.room_id != room.id for c in filtered)
    assert all(c.status_key == "available" for c in filtered)

def test_same_day_turnaround_confirmed_not_in_available(db) -> None:
    """مغادرة اليوم + تأكيد وصول نفس اليوم لا يظهر في المتاحة."""
    from modules.hotel.dashboard import (
        build_front_desk_summary,
        build_room_dashboard,
        filter_dashboard_by_view,
    )

    uid = _uid(db)
    rt, room = _room(db)
    today = date.today()

    current = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="مغادر صباحاً",
        guest_phone="0504444441",
        guest_email=None,
        check_in=today - timedelta(days=1),
        check_out=today,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm_checkin(db, current, uid)

    future = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="قادم عصراً",
        guest_phone="0504444442",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(future.id),
        amount=future.accommodation_total,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(future.id), user_id=uid)
    db.flush()

    cards, counts = build_room_dashboard(db, day=today)
    card = next(c for c in cards if c.room_id == room.id)
    assert card.list_in_available is False
    summary = build_front_desk_summary(db, cards=cards, counts=counts, day=today)
    filtered, _s, _l = filter_dashboard_by_view(cards, summary, "available")
    assert all(c.room_id != room.id for c in filtered)


def test_occupied_without_future_booking_not_in_available(db) -> None:
    """شقة مسكونة بلا حجز قادم لا تظهر في «المتاحة»."""
    from modules.hotel.dashboard import (
        build_front_desk_summary,
        build_room_dashboard,
        filter_dashboard_by_view,
    )

    uid = _uid(db)
    rt, room = _room(db)
    today = date.today()
    stay_out = today + timedelta(days=5)

    current = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل فقط",
        guest_phone="0503333333",
        guest_email=None,
        check_in=today,
        check_out=stay_out,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    _pay_confirm_checkin(db, current, uid)

    cards, counts = build_room_dashboard(db, day=today)
    card = next(c for c in cards if c.room_id == room.id)
    assert card.list_in_available is False
    summary = build_front_desk_summary(db, cards=cards, counts=counts, day=today)
    filtered, _s, _l = filter_dashboard_by_view(cards, summary, "available")
    assert all(c.room_id != room.id for c in filtered)

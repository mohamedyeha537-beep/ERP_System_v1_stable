"""ضبط مجموعة شقق العرض: تراجع تسكين / إعادة تأكيد / توحيد الموعد."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_q_group_resched_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    check_in_booking,
    confirm_booking,
    create_booking,
    mark_no_show,
    record_payment,
    reschedule_quotation_group,
    undo_check_in_booking,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.quotation_rooms import quotation_group_tag  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.settings.service import invalidate_settings_cache, set_setting  # noqa: E402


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


def _pay_and_confirm(db, booking):
    set_setting(db, "hotel_booking_prepayment_percent", "0")
    invalidate_settings_cache()
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal("10.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=_uid(db),
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=_uid(db), notify=False)
    db.flush()


def _two_rooms(db):
    rt = HotelRoomType(
        name_ar=f"TG-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("400.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    rooms = []
    for num in ("501", "502"):
        r = HotelRoom(
            number=num,
            name_ar=f"غرفة {num}",
            room_type_id=int(rt.id),
            nightly_price=Decimal("400.000"),
            is_active=True,
        )
        db.add(r)
        rooms.append(r)
    db.flush()
    return rooms


def test_undo_check_in_then_group_reschedule(db):
    rooms = _two_rooms(db)
    today = date.today()
    ci = today
    co = today + timedelta(days=1)
    new_in = today + timedelta(days=3)
    new_out = today + timedelta(days=4)
    uid = _uid(db)

    primary = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="مجموعة",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=ci,
        check_out=co,
        room_type_id=int(rooms[0].room_type_id),
        room_id=int(rooms[0].id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
        company_name="مجموعة",
        auto_confirm=False,
    )
    tag = quotation_group_tag(primary.reference)
    primary.internal_notes = tag
    _pay_and_confirm(db, primary)
    check_in_booking(
        db,
        int(primary.id),
        room_id=int(rooms[0].id),
        user_id=uid,
        override_early_block=True,
        allow_unready_room=True,
    )

    sibling = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="مجموعة",
        guest_phone=primary.guest_phone,
        guest_email=None,
        check_in=ci,
        check_out=co,
        room_type_id=int(rooms[1].room_type_id),
        room_id=int(rooms[1].id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
        company_name="مجموعة",
        auto_confirm=False,
        internal_notes=tag + f" ← من {primary.reference}",
    )
    sibling.quotation_notes = f"من عرض {primary.reference} — غرفة 502"
    _pay_and_confirm(db, sibling)
    mark_no_show(db, int(sibling.id), user_id=uid, reason="اختبار")

    undo_check_in_booking(
        db, int(primary.id), user_id=uid, reason="تسكين بالخطأ للاختبار"
    )
    db.refresh(primary)
    assert primary.booking_status == BookingStatus.CONFIRMED

    updated = reschedule_quotation_group(
        db,
        int(primary.id),
        new_check_in=new_in,
        new_check_out=new_out,
        user_id=uid,
        reason="تأجيل مجموعة العرض",
    )
    assert len(updated) >= 2
    db.refresh(primary)
    db.refresh(sibling)
    assert primary.check_in == new_in
    assert primary.check_out == new_out
    assert primary.booking_status == BookingStatus.CONFIRMED
    assert sibling.check_in == new_in
    assert sibling.booking_status == BookingStatus.CONFIRMED

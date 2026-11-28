"""لا تُرسل مطالبة سداد إن كان الحساب خالصاً أو لصالح الزبون."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_claim_no_credit_{uuid.uuid4().hex[:8]}.db"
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
    check_out_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402
from modules.notifications.hotel_hooks import (  # noqa: E402
    emit_hotel_balance_claim,
    emit_hotel_daily_guest_reminders,
)
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402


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


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _checked_out_with_credit(db):
    """مغادر بعد دفع زيادة → رصيد دائن (لا مستحق)."""
    uid = _uid(db)
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"C{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="زبونة برصيد",
        guest_phone="0922222222",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    # دفع أكثر من الإقامة ليظهر رصيد
    record_payment(
        db,
        int(booking.id),
        amount=Decimal(str(booking.accommodation_total or 0)) + Decimal("50.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(booking.id), user_id=uid)
    check_in_booking(
        db, int(booking.id), room_id=int(booking.room_id), user_id=uid
    )
    booking.claim_wa_until_paid = True
    booking.follow_up_at = today
    check_out_booking(
        db,
        int(booking.id),
        user_id=uid,
        actual_departure=today,
        never_stayed=True,
        never_stayed_reason="اختبار — لم تسكن",
        credit_disposition="wallet",
    )
    db.flush()
    db.refresh(booking)
    return booking


def test_emit_claim_blocked_when_no_due(db) -> None:
    booking = _checked_out_with_credit(db)
    assert booking.booking_status == BookingStatus.CHECKED_OUT
    ok, err = emit_hotel_balance_claim(db, booking, immediate=True)
    assert ok is False
    # مغادر يُرفض قبل فحص الرصيد — أو رفض لعدم وجود مستحق
    assert (
        "مغادر" in err
        or "غير نشط" in err
        or "مستحق" in err
        or "رصيد" in err
        or "خالص" in err
    )


def _checked_out_with_debt(db):
    """مغادر مع متبقٍ على الحساب (ذمة) — إدراج مباشر لتفادي شرط العربون."""
    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        HotelBooking,
        RecordKind,
    )

    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"D{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"DEBT-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="مغادر بذمة",
        guest_phone="0933333333",
        room_id=int(room.id),
        check_in=today - timedelta(days=2),
        check_out=today - timedelta(days=1),
        booking_status=BookingStatus.CHECKED_OUT,
        payment_status=BookingPaymentStatus.UNPAID,
        accommodation_total=Decimal("100.000"),
        nightly_rate=Decimal("100.000"),
        paid_amount=Decimal("0"),
        adults=1,
        claim_wa_until_paid=True,
        follow_up_at=today,
    )
    db.add(booking)
    db.flush()
    db.refresh(booking)
    return booking


def test_emit_claim_blocked_when_checked_out_even_with_debt(db) -> None:
    booking = _checked_out_with_debt(db)
    assert booking.booking_status == BookingStatus.CHECKED_OUT
    with patch(
        "modules.notifications.service.NotificationService.emit_event"
    ) as mock_emit:
        ok, err = emit_hotel_balance_claim(db, booking, immediate=True)
        assert ok is False
        assert "مغادر" in err or "غير نشط" in err or "الذمم" in err
        mock_emit.assert_not_called()
    db.refresh(booking)
    assert booking.claim_wa_until_paid is False


def test_daily_reminders_skip_checked_out_even_with_watch(db) -> None:
    booking = _checked_out_with_credit(db)
    # أعد تفعيل تتبّع قديم بالخطأ كما كان يحدث سابقاً
    booking.claim_wa_until_paid = True
    booking.follow_up_at = date.today()
    db.flush()
    with patch(
        "modules.notifications.hotel_hooks.emit_hotel_balance_claim"
    ) as mock_claim:
        mock_claim.return_value = (True, "")
        emit_hotel_daily_guest_reminders(db)
        mock_claim.assert_not_called()
    db.refresh(booking)
    assert booking.claim_wa_until_paid is False


def test_daily_reminders_clear_stale_watch_on_departed_with_debt(db) -> None:
    booking = _checked_out_with_debt(db)
    booking.claim_wa_until_paid = True
    booking.follow_up_at = date.today()
    db.flush()
    with patch(
        "modules.notifications.hotel_hooks.emit_hotel_balance_claim"
    ) as mock_claim:
        mock_claim.return_value = (True, "")
        emit_hotel_daily_guest_reminders(db)
        mock_claim.assert_not_called()
    db.refresh(booking)
    assert booking.claim_wa_until_paid is False

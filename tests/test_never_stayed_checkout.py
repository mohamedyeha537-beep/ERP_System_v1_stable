"""مغادرة مع خيار «لم يسكن — استرداد كامل» تصفّر الإقامة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_never_stayed_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    BookingError,
    check_in_booking,
    check_out_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.departure_settlement import (  # noqa: E402
    accommodation_after_early_departure,
    preview_departure_settlement,
)
from modules.hotel.folio import build_guest_account  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402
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


def _checked_in_two_nights(db):
    uid = _uid(db)
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("590.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"N{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل لم يسكن",
        guest_phone="0911111111",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        notify_created=False,
    )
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
    return booking, uid, today


def test_never_stayed_zeros_accommodation_full_credit(db) -> None:
    booking, uid, today = _checked_in_two_nights(db)
    paid = Decimal(str(booking.accommodation_total or 0))
    assert paid >= Decimal("1000")

    preview = preview_departure_settlement(
        db, booking, actual_departure=today, never_stayed=True
    )
    assert preview.accommodation_actual == Decimal("0")
    assert preview.projected_refund_due == paid.quantize(Decimal("0.001"))

    out = check_out_booking(
        db,
        int(booking.id),
        user_id=uid,
        actual_departure=today,
        never_stayed=True,
        never_stayed_reason="لم يحضر وثيقة الزواج",
        credit_disposition="wallet",
    )
    db.flush()
    assert Decimal(str(out.accommodation_total or 0)) == Decimal("0")
    acct = build_guest_account(db, int(out.id))
    # بعد الترحيل للمحفظة الرصيد على الحجز صفر، والمدفوع للإقامة أُلغي
    assert acct.amount_due <= Decimal("0.0005")


def test_never_stayed_requires_reason(db) -> None:
    booking, uid, today = _checked_in_two_nights(db)
    with pytest.raises(BookingError, match="السبب"):
        check_out_booking(
            db,
            int(booking.id),
            user_id=uid,
            actual_departure=today,
            never_stayed=True,
            never_stayed_reason="ab",
        )


def test_accommodation_after_early_never_stayed_zero(db) -> None:
    booking, _uid_n, today = _checked_in_two_nights(db)
    old_out = booking.check_out
    old_acc = Decimal(str(booking.accommodation_total or 0))
    assert old_acc > 0
    assert (
        accommodation_after_early_departure(
            booking,
            actual_departure=today,
            old_check_out=old_out,
            never_stayed=True,
        )
        == Decimal("0")
    )
    # بدون الخيار تبقى ليلة واحدة على الأقل عند نفس يوم الوصول
    kept = accommodation_after_early_departure(
        booking,
        actual_departure=today,
        old_check_out=old_out,
        never_stayed=False,
    )
    assert kept > Decimal("0.0005")
    assert kept < old_acc

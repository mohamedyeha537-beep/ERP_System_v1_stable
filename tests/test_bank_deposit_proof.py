"""إلزام صورة إيصال الإيداع مع دفعة المصرف عند إنشاء الحجز."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_bank_deposit_proof_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.router_bookings import (  # noqa: E402
    _payment_method_needs_deposit_proof,
)
from modules.payments.models import PaymentMethod, PaymentMethodKind  # noqa: E402
from modules.payments.service import list_hotel_reception_collection_methods  # noqa: E402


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


def test_bank_method_needs_deposit_proof(db) -> None:
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    banks = [m for m in methods if m.kind == PaymentMethodKind.BANK or str(m.kind) == "BANK"]
    cash = [m for m in methods if m.kind == PaymentMethodKind.CASH or str(m.kind) == "CASH"]
    assert banks, "expected seeded bank reception method"
    assert cash, "expected seeded cash reception method"
    assert _payment_method_needs_deposit_proof(db, int(banks[0].id)) is True
    assert _payment_method_needs_deposit_proof(db, int(cash[0].id)) is False


def test_tawa_named_method_needs_proof(db) -> None:
    pm = PaymentMethod(
        name_ar=f"توا اختبار {uuid.uuid4().hex[:6]}",
        kind=PaymentMethodKind.OTHER,
        is_active=True,
        can_receive=True,
        can_pay=True,
        sort_order=99,
    )
    db.add(pm)
    db.flush()
    assert _payment_method_needs_deposit_proof(db, int(pm.id)) is True


def test_record_payment_accepts_proof_filename(db) -> None:
    """Regression: إنشاء الحجز كان يمرّر proof_filename فيسبب TypeError/500."""
    from datetime import date, timedelta

    from modules.hotel.booking_models import GuestType
    from modules.hotel.booking_service import create_booking, record_payment
    from modules.hotel.models import HotelRoom, HotelRoomType

    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"T{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    cash = next(
        m
        for m in methods
        if m.kind == PaymentMethodKind.CASH or str(m.kind) == "CASH"
    )
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="اختبار إيصال",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=None,
        notify_created=False,
    )
    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("50.000"),
        payment_method_id=int(cash.id),
        is_deposit=True,
        proof_filename="hotel/payment_proofs/test-proof.jpg",
        notify=False,
    )
    db.flush()
    assert pay.proof_filename == "hotel/payment_proofs/test-proof.jpg"


def test_record_payment_deposit_on_checked_out_requires_allow_closed(db) -> None:
    """إعادة عربون على حجز مغادر تحتاج allow_closed (مسار أدمن)."""
    from datetime import date, timedelta

    from modules.hotel.booking_models import BookingStatus, GuestType
    from modules.hotel.booking_service import BookingError, create_booking, record_payment
    from modules.hotel.models import HotelRoom, HotelRoomType

    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"T{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    cash = next(
        m
        for m in methods
        if m.kind == PaymentMethodKind.CASH or str(m.kind) == "CASH"
    )
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="مغادر عربون",
        guest_phone=f"092{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today - timedelta(days=2),
        check_out=today,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=None,
        notify_created=False,
    )
    booking.booking_status = BookingStatus.CHECKED_OUT
    db.flush()

    with pytest.raises(BookingError, match="مغلق"):
        record_payment(
            db,
            int(booking.id),
            amount=Decimal("49.000"),
            payment_method_id=int(cash.id),
            is_deposit=True,
            notify=False,
        )

    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("49.000"),
        payment_method_id=int(cash.id),
        is_deposit=True,
        allow_closed=True,
        note="استعادة عربون حُذف بالخطأ",
        notify=False,
    )
    db.flush()
    assert pay.is_deposit is True
    assert Decimal(str(pay.amount)) == Decimal("49.000")
    assert Decimal(str(booking.deposit_amount or 0)) >= Decimal("49.000")

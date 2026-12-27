"""تصحيح وسيلة دفع حجز فندق بعد إقفال الجلسة دون إفساد كاش/مصرف."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_hotel_pay_correct_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("RUN_BACKGROUND_JOBS", "false")
os.environ.setdefault("SYNC_ENABLED", "false")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.gl.models import GlAccount, GlAccountType, GlJournalEntry  # noqa: E402
from modules.gl.posting import post_hotel_booking_payment_shadow  # noqa: E402
from modules.gl.service import activate_production_gl  # noqa: E402
from modules.hotel.booking_models import HotelBookingPayment  # noqa: E402
from modules.hotel.booking_service import create_booking, record_payment  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.payment_correction import (  # noqa: E402
    HotelPaymentCorrectionError,
    correct_hotel_booking_payment_method,
)
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.hotel.shift_service import compute_shift_summary  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    method_current_balance,
)


AMOUNT = Decimal("490.000")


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


def _admin_id(db) -> int:
    return int(db.scalar(select(User.id).where(User.username == "admin")))


def _enable_hotel_gl(db) -> None:
    for code, label, atype in (
        ("1114", "استقبال كاش", GlAccountType.ASSET),
        ("1124", "استقبال مصرف", GlAccountType.ASSET),
        ("4150", "إيراد فندق", GlAccountType.REVENUE),
        ("1110", "كاش", GlAccountType.ASSET),
        ("1120", "مصرف", GlAccountType.ASSET),
    ):
        if not db.scalar(select(GlAccount.id).where(GlAccount.code == code)):
            db.add(
                GlAccount(
                    code=code,
                    name_ar=label,
                    account_type=atype,
                    is_system=True,
                    is_active=True,
                    sort_order=0,
                )
            )
    db.flush()
    activate_production_gl(db)


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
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


def _closed_shift_with_cash_payment(db):
    uid = _admin_id(db)
    recv = ensure_hotel_reception_payment_methods(db)
    cash, bank = recv["CASH"], recv["BANK"]
    opened = datetime.now(timezone.utc) - timedelta(hours=6)
    closed = datetime.now(timezone.utc) - timedelta(minutes=30)
    shift = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.CLOSED,
        user_id=uid,
        closed_by_id=uid,
        scheduled_start=opened,
        scheduled_end=opened + timedelta(hours=8),
        opened_at=opened,
        closed_at=closed,
        opening_cash=Decimal("0.000"),
        opening_bank=Decimal("0.000"),
        cash_collected=AMOUNT,
        bank_collected=Decimal("0.000"),
        expected_cash=AMOUNT,
        expected_bank=Decimal("0.000"),
        counted_cash=AMOUNT,
        counted_bank=Decimal("0.000"),
        cash_difference=Decimal("0.000"),
        bank_difference=Decimal("0.000"),
        total_revenue=AMOUNT,
        close_snapshot_json='{"expected_cash":"490.000","expected_bank":"0.000"}',
    )
    db.add(shift)
    db.flush()

    rt, room = _room(db)
    booking = create_booking(
        db,
        guest_name="نزيل اختبار",
        guest_phone="0910000000",
        guest_email=None,
        check_in=opened.date(),
        check_out=(opened + timedelta(days=1)).date(),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        user_id=uid,
        auto_confirm=True,
        notify_created=False,
    )
    pay = record_payment(
        db,
        booking_id=int(booking.id),
        amount=AMOUNT,
        payment_method_id=int(cash.id),
        user_id=uid,
        hotel_shift_id=int(shift.id),
        notify=False,
        allow_closed=True,
    )
    db.flush()
    return shift, pay, cash, bank, uid


def test_correct_cash_to_bank_on_closed_shift_updates_totals_and_wallets(db):
    _enable_hotel_gl(db)
    shift, pay, cash, bank, uid = _closed_shift_with_cash_payment(db)
    # record_payment already posts GL safely; ensure posted for swap test
    post_hotel_booking_payment_shadow(db, pay)
    db.flush()

    cash_before = method_current_balance(db, cash.id)
    bank_before = method_current_balance(db, bank.id)
    assert cash_before >= AMOUNT

    correct_hotel_booking_payment_method(
        db,
        int(pay.id),
        int(bank.id),
        user_id=uid,
        reason="خطأ موظف — تحويل مصرفي",
    )
    db.flush()
    db.refresh(pay)
    db.refresh(shift)

    assert int(pay.payment_method_id) == int(bank.id)
    assert method_current_balance(db, cash.id) == cash_before - AMOUNT
    assert method_current_balance(db, bank.id) == bank_before + AMOUNT

    summary = compute_shift_summary(db, shift)
    assert summary.cash_collected == Decimal("0.000")
    assert summary.bank_collected == AMOUNT
    assert _money(shift.cash_collected) == Decimal("0.000")
    assert _money(shift.bank_collected) == AMOUNT
    assert _money(shift.cash_difference) == Decimal("0.000")
    assert _money(shift.bank_difference) == Decimal("0.000")

    swap = db.scalar(
        select(GlJournalEntry).where(
            GlJournalEntry.source_type == "hotel_receipt_method_swap",
            GlJournalEntry.source_id == pay.id,
        )
    )
    assert swap is not None


def test_blocks_after_treasury_handoff(db):
    shift, pay, cash, bank, uid = _closed_shift_with_cash_payment(db)
    shift.treasury_handoff_at = datetime.now(timezone.utc)
    db.flush()
    with pytest.raises(HotelPaymentCorrectionError, match="تسليم الخزينة"):
        correct_hotel_booking_payment_method(
            db, int(pay.id), int(bank.id), user_id=uid
        )


def _money(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.001"))

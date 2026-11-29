"""استرداد حجز من جلسة سابقة لا يُفترض أن يُفلت الدرج سالباً."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_shift_refund_drawer_{uuid.uuid4().hex[:8]}.db"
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
    create_booking,
    record_payment,
    refund_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.shift_activity import compute_hotel_shift_activity  # noqa: E402
from modules.hotel.shift_close_rows import hotel_shift_expected_drawers  # noqa: E402
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.hotel.shift_service import close_shift  # noqa: E402
from modules.payments.models import PaymentMethodKind, PaymentTransferType  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    ensure_hotel_treasury_payment_methods,
    record_owner_capital,
)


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
    return int(db.query(User).filter(User.username == "admin").one().id)


def _shift(
    db,
    *,
    opened_at: datetime,
    opening_cash: Decimal,
    status: HotelShiftStatus = HotelShiftStatus.OPEN,
) -> HotelShift:
    uid = _admin_id(db)
    sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=status,
        user_id=uid,
        scheduled_start=opened_at,
        scheduled_end=opened_at + timedelta(hours=8),
        opened_at=opened_at,
        opening_cash=opening_cash,
        opening_bank=Decimal("0"),
    )
    if status == HotelShiftStatus.CLOSED:
        sh.closed_at = opened_at + timedelta(hours=7)
        sh.closed_by_id = uid
    db.add(sh)
    db.flush()
    return sh


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("590.000"),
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


def _fund_hotel_treasury(db, amount: Decimal = Decimal("20000.000")) -> None:
    treas = ensure_hotel_treasury_payment_methods(db)
    record_owner_capital(
        db,
        to_payment_method_id=int(treas["CASH"].id),
        amount=amount,
        user_id=_admin_id(db),
        note="تمويل اختبار خزينة الفندق",
    )


def test_refund_prior_shift_payment_auto_funds_drawer(db):
    """دفعة قديمة + استرداد اليوم → تغذية تلقائية ومتوقع الدرج ≥ 0."""
    _fund_hotel_treasury(db)
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    uid = _admin_id(db)

    t0 = datetime.now(timezone.utc) - timedelta(days=2)
    old_shift = _shift(db, opened_at=t0, opening_cash=Decimal("0"), status=HotelShiftStatus.CLOSED)

    _rt, room = _room(db)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="زبون استرداد",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today - timedelta(days=2),
        check_out=today - timedelta(days=1),
        room_type_id=int(_rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("7840.000"),
        payment_method_id=int(cash_pm.id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    pay.hotel_shift_id = int(old_shift.id)
    pay.created_at = t0 + timedelta(hours=1)
    db.flush()

    opened = datetime.now(timezone.utc) - timedelta(hours=2)
    current = _shift(db, opened_at=opened, opening_cash=Decimal("410.000"))

    refund_amt = Decimal("6070.000")
    refund_payment(
        db,
        int(pay.id),
        amount=refund_amt,
        reason="استرداد رصيد عند تسجيل المغادرة",
        user_id=uid,
        payment_method_id=int(cash_pm.id),
    )
    db.flush()

    from modules.payments.models import PaymentTransfer

    funds = list(
        db.query(PaymentTransfer)
        .filter(PaymentTransfer.transfer_type == PaymentTransferType.REFUND_SETTLEMENT)
        .all()
    )
    assert funds, "expected REFUND_SETTLEMENT funding transfer"
    assert any(
        Decimal(str(f.amount)) >= Decimal("5660.000") for f in funds
    ), "should fund drawer shortfall (~6070-410)"

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    exp_cash, exp_bank, _, _ = hotel_shift_expected_drawers(db, current, activity)
    assert exp_cash >= Decimal("-0.001"), f"expected cash should not be negative: {exp_cash}"
    assert exp_bank >= Decimal("-0.001")


def test_close_shift_auto_reconciles_negative_drawer(db):
    """إذا وُجد استرداد قديم بدون تغذية، الإقفال يُغذّي الدرج تلقائياً."""
    _fund_hotel_treasury(db)
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    uid = _admin_id(db)

    opened = datetime.now(timezone.utc) - timedelta(hours=3)
    shift = _shift(db, opened_at=opened, opening_cash=Decimal("410.000"))

    _rt, room = _room(db)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="زبون إقفال",
        guest_phone=f"092{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(_rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("5000.000"),
        payment_method_id=int(cash_pm.id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    # محاكاة: دفعة قديمة لكن الاسترداد سُجّل في الجلسة الحالية بدون تغذية
    pay.created_at = opened - timedelta(days=1)
    db.flush()

    from modules.hotel.booking_models import HotelBookingPaymentRefund

    ref = HotelBookingPaymentRefund(
        payment_id=int(pay.id),
        amount=Decimal("5000.000"),
        payment_method_id=int(cash_pm.id),
        reason="استرداد اختبار",
        approved_by_id=uid,
        hotel_shift_id=int(shift.id),
        created_at=opened + timedelta(minutes=30),
    )
    db.add(ref)
    db.flush()

    end = datetime.now(timezone.utc)
    activity = compute_hotel_shift_activity(db, opened, end)
    exp_before, _, _, _ = hotel_shift_expected_drawers(db, shift, activity)
    assert exp_before < Decimal("-0.5"), "setup: drawer should be negative before close"

    close_shift(
        db,
        int(shift.id),
        user_id=uid,
        counted_cash=Decimal("0"),
        counted_bank=Decimal("0"),
        closing_note="اختبار إقفال بعد تغذية تلقائية",
        require_counts=True,
        close_destination="TREASURY",
    )
    db.flush()
    db.refresh(shift)
    assert shift.status == HotelShiftStatus.CLOSED
    assert Decimal(str(shift.expected_cash or 0)) >= Decimal("-0.001")


def test_cash_mispost_moved_to_owner_and_reception_bank_adjusts_expected(db):
    """تحصيل كاش خُصّم لاحقاً: 196 للمالك و400 لمصرف الاستقبال يخرجان من متوقع الكاش."""
    from modules.hotel.shift_handoff import sum_hotel_reception_midshift_funding
    from modules.payments.models import PaymentTransfer
    from modules.payments.service import (
        TRANSFER_STATUS_POSTED,
        ensure_owner_equity_payment_methods,
    )

    recv = ensure_hotel_reception_payment_methods(db)
    owners = ensure_owner_equity_payment_methods(db)
    opened = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
    end = opened + timedelta(hours=5)
    db.add(
        PaymentTransfer(
            transfer_type=PaymentTransferType.OWNER_DRAW,
            from_payment_method_id=int(recv["CASH"].id),
            to_payment_method_id=int(owners["BANK"].id),
            amount=Decimal("196.000"),
            note="تسوية قيمة أُدخلت كاش بدل المصرف",
            status=TRANSFER_STATUS_POSTED,
            created_at=opened + timedelta(hours=3),
        )
    )
    db.add(
        PaymentTransfer(
            transfer_type=PaymentTransferType.MANUAL,
            from_payment_method_id=int(recv["CASH"].id),
            to_payment_method_id=int(recv["BANK"].id),
            amount=Decimal("400.000"),
            note="تسوية قيمة أُدخلت كاش بدل المصرف",
            status=TRANSFER_STATUS_POSTED,
            created_at=opened + timedelta(hours=3, minutes=1),
        )
    )
    db.flush()
    cash_net, bank_net = sum_hotel_reception_midshift_funding(
        db, opened_at=opened, end_at=end
    )
    assert cash_net == Decimal("-596.000")
    assert bank_net == Decimal("400.000")

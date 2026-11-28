"""شحن المحفظة يدخل قبض جلسة الفندق؛ خصم المحفظة على الحجز لا يُضاعف النقد."""
from __future__ import annotations

import io
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

_DB_NAME = f"./tests/test_hotel_shift_wallet_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import CustomerWalletTransaction  # noqa: E402
from modules.customers.service import adjust_wallet, create_customer  # noqa: E402
from modules.customers.wallet_topup import topup_customer_wallet_with_receipt  # noqa: E402
from modules.hotel.shift_activity import (  # noqa: E402
    HotelShiftActivitySummary,
    compute_hotel_shift_activity,
)
from modules.hotel.shift_close_rows import (  # noqa: E402
    build_hotel_shift_close_rows,
    hotel_shift_expected_drawers,
)
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    list_hotel_reception_collection_methods,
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
    u = db.query(User).filter(User.username == "admin").one()
    return int(u.id)


def _phone(prefix: str = "091") -> str:
    # 10 digits starting with 09
    return f"{prefix}{uuid.uuid4().int % 10_000_000:07d}"[:10]


def _fake_proof() -> UploadFile:
    return UploadFile(
        filename="proof.jpg",
        file=io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 64),
    )


def _make_open_shift(
    db, *, opened_at: datetime, opening_cash: Decimal = Decimal("0")
) -> HotelShift:
    uid = _admin_id(db)
    shift = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.OPEN,
        user_id=uid,
        scheduled_start=opened_at,
        scheduled_end=opened_at + timedelta(hours=8),
        opened_at=opened_at,
        opening_cash=opening_cash,
        opening_bank=Decimal("0"),
    )
    db.add(shift)
    db.flush()
    return shift


def test_wallet_topup_bank_counts_in_session_drawers(db):
    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    shift = _make_open_shift(db, opened_at=opened)
    recv = ensure_hotel_reception_payment_methods(db)
    bank_pm = recv["BANK"]
    customer = create_customer(db, phone=_phone("091"), name="نزيل شحن")
    amount = Decimal("20000.000")
    _c, txn, tf = topup_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=amount,
        payment_method_id=int(bank_pm.id),
        user_id=_admin_id(db),
        note="اختبار شحن",
        proof_upload=_fake_proof(),
        bank_ref="TXN-TEST-20000",
    )
    assert txn.transfer_id == int(tf.id)
    assert int(tf.to_payment_method_id) == int(bank_pm.id)

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    assert activity.wallet_topup_count >= 1
    assert activity.wallet_topups_bank == amount
    assert activity.wallet_topups_cash == Decimal("0.000")

    exp_cash, exp_bank, _cx, _bx = hotel_shift_expected_drawers(db, shift, activity)
    assert exp_bank == amount
    assert exp_cash == Decimal("0.000")

    rows = build_hotel_shift_close_rows(
        activity,
        expected_cash=exp_cash,
        expected_bank=exp_bank,
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    bank_row = next(r for r in rows if r.key == "bank")
    assert "شحن محفظة" in bank_row.subtitle
    assert "20000" in bank_row.subtitle.replace(",", "")


def test_wallet_topup_cash_via_receipt(db):
    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    shift = _make_open_shift(db, opened_at=opened, opening_cash=Decimal("100.000"))
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    customer = create_customer(db, phone=_phone("092"), name="نزيل كاش")
    amount = Decimal("150.000")
    _c, txn, tf = topup_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=amount,
        payment_method_id=int(cash_pm.id),
        user_id=_admin_id(db),
    )
    assert txn.transfer_id == tf.id

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    assert activity.wallet_topups_cash == amount
    assert activity.wallet_topups_bank == Decimal("0.000")

    exp_cash, exp_bank, *_ = hotel_shift_expected_drawers(db, shift, activity)
    assert exp_cash == Decimal("250.000")
    assert exp_bank == Decimal("0.000")


def test_owner_capital_without_wallet_link_excluded(db):
    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    _make_open_shift(db, opened_at=opened)
    recv = ensure_hotel_reception_payment_methods(db)
    bank_pm = recv["BANK"]
    record_owner_capital(
        db,
        to_payment_method_id=int(bank_pm.id),
        amount=Decimal("999.000"),
        user_id=_admin_id(db),
        note="إيداع مالك عام — بدون محفظة",
        bank_ref="NO-WALLET",
    )
    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    assert activity.wallet_topup_count == 0
    assert activity.wallet_topups_bank == Decimal("0.000")
    # لا يوجد ربط محفظة حتى لو وُجدت حركة OWNER_CAPITAL
    assert (
        db.query(CustomerWalletTransaction)
        .filter(CustomerWalletTransaction.transfer_id.isnot(None))
        .count()
        == 0
    )


def test_wallet_spend_does_not_inflate_session_cash(db):
    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    shift = _make_open_shift(db, opened_at=opened)
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    customer = create_customer(db, phone=_phone("093"), name="نزيل خصم")
    topup_amt = Decimal("500.000")
    topup_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=topup_amt,
        payment_method_id=int(cash_pm.id),
        user_id=_admin_id(db),
    )
    adjust_wallet(
        db,
        int(customer.id),
        amount=Decimal("-200.000"),
        note="خصم من الرصيد لحجز TEST-REF",
        user_id=_admin_id(db),
    )

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    assert activity.wallet_topups_cash == topup_amt
    assert activity.booking_payments_cash == Decimal("0.000")
    assert activity.booking_payments_bank == Decimal("0.000")
    exp_cash, *_ = hotel_shift_expected_drawers(db, shift, activity)
    assert exp_cash == topup_amt


def test_wallet_payout_reduces_expected_cash(db):
    """صرف استرداد محفظة من درج الاستقبال يُخصم من متوقع الكاش عند الإقفال."""
    from modules.customers.wallet_credits import payout_customer_wallet_with_receipt
    from modules.hotel.shift_expenses import sum_hotel_shift_cash_expenses

    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    shift = _make_open_shift(db, opened_at=opened, opening_cash=Decimal("2000.000"))
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    customer = create_customer(db, phone=_phone("092"), name="له فائض")
    adjust_wallet(db, int(customer.id), amount=Decimal("1500.000"), note="رصيد اختبار")
    db.flush()

    _c, _txn, purchase = payout_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=Decimal("1500.000"),
        payment_method_id=int(cash_pm.id),
        user_id=_admin_id(db),
        note="صرف اختبار",
    )
    db.flush()
    assert int(getattr(purchase, "hotel_shift_id", 0) or 0) == int(shift.id)
    assert sum_hotel_shift_cash_expenses(db, int(shift.id)) == Decimal("1500.000")

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    activity = compute_hotel_shift_activity(db, opened, end)
    exp_cash, *_ = hotel_shift_expected_drawers(db, shift, activity)
    assert exp_cash == Decimal("500.000")


def test_close_rows_subtitle_mentions_wallet_when_present():
    activity = HotelShiftActivitySummary(
        booking_payments_cash=Decimal("10"),
        meals_settled_cash=Decimal("5"),
        wallet_topups_cash=Decimal("20"),
        wallet_topups_bank=Decimal("100"),
        wallet_topup_count=2,
    )
    rows = build_hotel_shift_close_rows(
        activity,
        expected_cash=Decimal("35"),
        expected_bank=Decimal("100"),
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    cash_row = next(r for r in rows if r.key == "cash")
    bank_row = next(r for r in rows if r.key == "bank")
    assert "شحن محفظة 20" in cash_row.subtitle
    assert "شحن محفظة 100" in bank_row.subtitle


def test_list_reception_methods_available(db):
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    names = {m.name_ar for m in methods}
    assert any("كاش" in n for n in names)
    assert any("مصرف" in n for n in names)

"""رصيد استقبال متبقٍ عند الفتح لا يُفسد متوقع الإقفال."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_shift_leftover_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.shift_close_rows import (  # noqa: E402
    resolve_hotel_shift_close_expectation,
    validate_hotel_shift_close_counts,
)
from modules.hotel.shift_handoff import (  # noqa: E402
    absorb_reception_balances_into_opening,
    repair_understated_opening_from_wallet_gap,
)
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.payments.models import PaymentTransferType  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    ensure_hotel_treasury_payment_methods,
    method_current_balance,
    record_manual_transfer,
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


def _seed_treasury(db, *, cash: Decimal, bank: Decimal) -> None:
    treas = ensure_hotel_treasury_payment_methods(db)
    uid = _admin_id(db)
    if cash > 0:
        record_owner_capital(
            db,
            to_payment_method_id=int(treas["CASH"].id),
            amount=cash,
            user_id=uid,
            note="تمويل اختبار",
        )
    if bank > 0:
        record_owner_capital(
            db,
            to_payment_method_id=int(treas["BANK"].id),
            amount=bank,
            user_id=uid,
            note="تمويل اختبار",
            bank_ref=f"TEST-{uuid.uuid4().hex[:8]}",
        )


def _xfer(db, *, frm, to, amount, uid, note):
    return record_manual_transfer(
        db,
        from_payment_method_id=int(frm),
        to_payment_method_id=int(to),
        amount=Decimal(str(amount)),
        user_id=uid,
        note=note,
        transfer_type=PaymentTransferType.MANUAL,
        bank_ref=f"T-{uuid.uuid4().hex[:8]}",
    )


def _open_shift(db, *, opened_at: datetime, name: str = "اختبار") -> HotelShift:
    uid = _admin_id(db)
    sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar=name,
        status=HotelShiftStatus.OPEN,
        user_id=uid,
        scheduled_start=opened_at,
        scheduled_end=opened_at + timedelta(hours=8),
        opened_at=opened_at,
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    db.add(sh)
    db.flush()
    return sh


def test_absorb_leftover_into_opening(db):
    _seed_treasury(db, cash=Decimal("100"), bank=Decimal("2500"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    uid = _admin_id(db)
    _xfer(
        db,
        frm=treas["CASH"].id,
        to=recv["CASH"].id,
        amount="18",
        uid=uid,
        note="متبقي سابق",
    )
    _xfer(
        db,
        frm=treas["BANK"].id,
        to=recv["BANK"].id,
        amount="2190",
        uid=uid,
        note="متبقي سابق",
    )
    sh = _open_shift(db, opened_at=datetime.now(timezone.utc))
    add_c, add_b = absorb_reception_balances_into_opening(db, sh)
    assert add_c == Decimal("18.000")
    assert add_b == Decimal("2190.000")
    assert Decimal(str(sh.opening_cash)) == Decimal("18.000")
    assert Decimal(str(sh.opening_bank)) == Decimal("2190.000")


def test_repair_opening_zeroes_negative_expected_from_preopen_sweep(db):
    _seed_treasury(db, cash=Decimal("50"), bank=Decimal("3000"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    uid = _admin_id(db)
    # متبقٍ قبل فتح الجلسة
    _xfer(
        db,
        frm=treas["CASH"].id,
        to=recv["CASH"].id,
        amount="18",
        uid=uid,
        note="متبقي",
    )
    _xfer(
        db,
        frm=treas["BANK"].id,
        to=recv["BANK"].id,
        amount="2190",
        uid=uid,
        note="متبقي",
    )
    opened = datetime.now(timezone.utc)
    sh = _open_shift(db, opened_at=opened, name="73")
    # سحب بعد الفتح فقط (داخل نافذة الجلسة)
    _xfer(
        db,
        frm=recv["CASH"].id,
        to=treas["CASH"].id,
        amount="18",
        uid=uid,
        note="تصفير",
    )
    _xfer(
        db,
        frm=recv["BANK"].id,
        to=treas["BANK"].id,
        amount="2190",
        uid=uid,
        note="تصفير",
    )

    _act, exp_c0, exp_b0, _, _ = resolve_hotel_shift_close_expectation(
        db, sh, repair_opening=False
    )
    assert exp_c0 == Decimal("-18.000")
    assert exp_b0 == Decimal("-2190.000")

    added_c, added_b = repair_understated_opening_from_wallet_gap(db, sh)
    assert added_c == Decimal("18.000")
    assert added_b == Decimal("2190.000")

    _act, exp_c, exp_b, _, _ = resolve_hotel_shift_close_expectation(
        db, sh, repair_opening=False
    )
    assert exp_c == Decimal("0.000")
    assert exp_b == Decimal("0.000")
    assert method_current_balance(db, recv["CASH"].id) == Decimal("0.000")
    assert method_current_balance(db, recv["BANK"].id) == Decimal("0.000")
    validate_hotel_shift_close_counts(
        expected_cash=exp_c,
        expected_bank=exp_b,
        counted_cash=Decimal("0"),
        counted_bank=Decimal("0"),
    )

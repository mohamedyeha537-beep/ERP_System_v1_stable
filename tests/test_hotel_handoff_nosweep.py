"""اعتماد خزينة الفندق: لا يكنس مال جلسات أخرى + اعتماد إن سبق المال في الخزينة."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_handoff_nosweep_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.shift_handoff import (  # noqa: E402
    absorb_reception_balances_into_opening,
    approve_hotel_shift_handoff,
    sweep_remaining_reception_to_treasury_after_handoff,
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
from modules.payments.shift_carry import CLOSE_DEST_TREASURY  # noqa: E402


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
            bank_ref=f"B-{uuid.uuid4().hex[:8]}",
        )


def _xfer(db, *, frm, to, amount, note, ttype=PaymentTransferType.MANUAL):
    return record_manual_transfer(
        db,
        from_payment_method_id=int(frm),
        to_payment_method_id=int(to),
        amount=Decimal(str(amount)),
        user_id=_admin_id(db),
        note=note,
        transfer_type=ttype,
        bank_ref=f"T-{uuid.uuid4().hex[:8]}",
    )


def test_sweep_is_noop(db):
    _seed_treasury(db, cash=Decimal("500"), bank=Decimal("0"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    _xfer(
        db,
        frm=treas["CASH"].id,
        to=recv["CASH"].id,
        amount="200",
        note="إلى الاستقبال",
    )
    before = method_current_balance(db, recv["CASH"].id)
    done = sweep_remaining_reception_to_treasury_after_handoff(
        db, shift_id=1, user_id=_admin_id(db)
    )
    assert done == []
    assert method_current_balance(db, recv["CASH"].id) == before


def test_approve_does_not_sweep_other_shift_money(db):
    _seed_treasury(db, cash=Decimal("5000"), bank=Decimal("100"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    _xfer(
        db,
        frm=treas["CASH"].id,
        to=recv["CASH"].id,
        amount="4000",
        note="رصيد استقبال مشترك",
    )
    now = datetime.now(timezone.utc)
    sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.CLOSED,
        user_id=_admin_id(db),
        scheduled_start=now - timedelta(hours=8),
        scheduled_end=now - timedelta(hours=1),
        opened_at=now - timedelta(hours=8),
        closed_at=now - timedelta(hours=1),
        counted_cash=Decimal("1000"),
        counted_bank=Decimal("0"),
        expected_cash=Decimal("1000"),
        expected_bank=Decimal("0"),
        close_destination=CLOSE_DEST_TREASURY,
    )
    db.add(sh)
    db.flush()
    approve_hotel_shift_handoff(
        db, shift_id=sh.id, user_id=_admin_id(db), admin_username="admin"
    )
    assert method_current_balance(db, recv["CASH"].id) == Decimal("3000.000")
    assert sh.treasury_handoff_at is not None


def test_absorb_skips_pending_treasury_claims(db):
    _seed_treasury(db, cash=Decimal("5000"), bank=Decimal("100"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    _xfer(
        db,
        frm=treas["CASH"].id,
        to=recv["CASH"].id,
        amount="2000",
        note="رصيد",
    )
    now = datetime.now(timezone.utc)
    pending = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="معلّقة",
        status=HotelShiftStatus.CLOSED,
        user_id=_admin_id(db),
        scheduled_start=now - timedelta(hours=5),
        scheduled_end=now - timedelta(hours=1),
        opened_at=now - timedelta(hours=5),
        closed_at=now - timedelta(hours=1),
        counted_cash=Decimal("1500"),
        counted_bank=Decimal("0"),
        expected_cash=Decimal("1500"),
        expected_bank=Decimal("0"),
        close_destination=CLOSE_DEST_TREASURY,
    )
    db.add(pending)
    db.flush()
    open_sh = HotelShift(
        property_id=1,
        shift_number=2,
        shift_name_ar="جديدة",
        status=HotelShiftStatus.OPEN,
        user_id=_admin_id(db),
        scheduled_start=now,
        scheduled_end=now + timedelta(hours=8),
        opened_at=now,
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    db.add(open_sh)
    db.flush()
    add_c, _add_b = absorb_reception_balances_into_opening(db, open_sh)
    assert add_c == Decimal("500.000")
    assert open_sh.opening_cash == Decimal("500.000")


def test_approve_when_already_swept_to_treasury(db):
    _seed_treasury(db, cash=Decimal("100"), bank=Decimal("100"))
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    uid = _admin_id(db)
    record_owner_capital(
        db,
        to_payment_method_id=int(recv["CASH"].id),
        amount=Decimal("1997"),
        user_id=uid,
        note="قبض مؤقت كاش",
    )
    record_owner_capital(
        db,
        to_payment_method_id=int(recv["BANK"].id),
        amount=Decimal("16590"),
        user_id=uid,
        note="قبض مؤقت مصرف",
        bank_ref=f"W-{uuid.uuid4().hex[:8]}",
    )
    _xfer(
        db,
        frm=recv["CASH"].id,
        to=treas["CASH"].id,
        amount="1997",
        note="متبقي استقبال بعد اعتماد جلسة فندق #48 — إلى خزينة",
        ttype=PaymentTransferType.SHIFT_HANDOFF,
    )
    _xfer(
        db,
        frm=recv["BANK"].id,
        to=treas["BANK"].id,
        amount="16590",
        note="متبقي استقبال بعد اعتماد جلسة فندق #48 — إلى خزينة",
        ttype=PaymentTransferType.SHIFT_HANDOFF,
    )
    assert method_current_balance(db, recv["CASH"].id) == Decimal("0.000")
    assert method_current_balance(db, recv["BANK"].id) == Decimal("0.000")

    now = datetime.now(timezone.utc)
    sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="عالق",
        status=HotelShiftStatus.CLOSED,
        user_id=uid,
        scheduled_start=now - timedelta(days=2),
        scheduled_end=now - timedelta(days=1),
        opened_at=now - timedelta(days=2),
        closed_at=now - timedelta(days=1),
        counted_cash=Decimal("1997"),
        counted_bank=Decimal("16590"),
        expected_cash=Decimal("1997"),
        expected_bank=Decimal("16590"),
        close_destination=CLOSE_DEST_TREASURY,
    )
    db.add(sh)
    db.flush()
    approve_hotel_shift_handoff(
        db, shift_id=sh.id, user_id=uid, admin_username="khazina"
    )
    assert sh.treasury_handoff_at is not None
    assert "سبق في الخزينة" in (sh.closing_note or "")
    assert method_current_balance(db, recv["CASH"].id) == Decimal("0.000")

"""اعتماد خزينة الفندق: لا عجز وهمي عن العهدة المسلَّمة + لا مطالبة مزدوجة عند إعادة المسودة."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_handoff_reopen_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from sqlalchemy import select  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.shift_handoff import (  # noqa: E402
    _handoff_forward_transfers,
    approve_hotel_shift_handoff,
    release_reopened_leftover_from_open_shift,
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
from modules.payments.shift_handover_models import (  # noqa: E402
    ShiftHandover,
    ShiftHandoverKind,
    ShiftHandoverStatus,
)
from modules.payments.shift_variances import ShiftVariance  # noqa: E402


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


def _fund_reception(db, *, cash: Decimal, bank: Decimal) -> dict:
    recv = ensure_hotel_reception_payment_methods(db)
    uid = _admin_id(db)
    if cash > 0:
        record_owner_capital(
            db, to_payment_method_id=int(recv["CASH"].id), amount=cash, user_id=uid, note="قبض"
        )
    if bank > 0:
        record_owner_capital(
            db,
            to_payment_method_id=int(recv["BANK"].id),
            amount=bank,
            user_id=uid,
            note="قبض",
            bank_ref=f"B-{uuid.uuid4().hex[:8]}",
        )
    return recv


def _closed_shift(db, *, cash: str, bank: str, approved_at=None) -> HotelShift:
    now = datetime.now(timezone.utc)
    sh = HotelShift(
        property_id=1,
        shift_number=3,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.CLOSED,
        user_id=_admin_id(db),
        scheduled_start=now - timedelta(hours=9),
        scheduled_end=now - timedelta(hours=1),
        opened_at=now - timedelta(hours=9),
        closed_at=now - timedelta(hours=1),
        counted_cash=Decimal(cash),
        counted_bank=Decimal(bank),
        expected_cash=Decimal(cash),
        expected_bank=Decimal(bank),
        close_destination=CLOSE_DEST_TREASURY,
        treasury_handoff_at=approved_at,
    )
    db.add(sh)
    db.flush()
    return sh


def _carry(db, sh: HotelShift, *, cash: str, bank: str) -> None:
    db.add(
        ShiftHandover(
            ref=f"HO-{uuid.uuid4().hex[:8]}",
            kind=ShiftHandoverKind.CASH_CARRY,
            status=ShiftHandoverStatus.CONFIRMED,
            domain="hotel",
            hotel_shift_id=sh.id,
            claimed_cash=Decimal(cash),
            claimed_bank=Decimal(bank),
            received_cash=Decimal(cash),
            received_bank=Decimal(bank),
            handover_at=datetime.now(timezone.utc),
        )
    )
    db.flush()


def test_approve_net_of_handovers_records_no_fake_shortage(db):
    recv = _fund_reception(db, cash=Decimal("860"), bank=Decimal("2200"))
    sh = _closed_shift(db, cash="860", bank="2200")
    _carry(db, sh, cash="780", bank="2200")

    approve_hotel_shift_handoff(db, shift_id=sh.id, user_id=_admin_id(db), admin_username="admin")

    assert method_current_balance(db, recv["CASH"].id) == Decimal("780.000")
    assert method_current_balance(db, recv["BANK"].id) == Decimal("2200.000")
    variances = db.scalars(
        select(ShiftVariance).where(ShiftVariance.hotel_shift_id == sh.id)
    ).all()
    assert variances == []


def test_release_absorbed_leftover_before_forced_close(db):
    recv = _fund_reception(db, cash=Decimal("860"), bank=Decimal("2200"))
    treas = ensure_hotel_treasury_payment_methods(db)
    approved_at = datetime.now(timezone.utc) - timedelta(minutes=30)
    src = _closed_shift(db, cash="860", bank="2200", approved_at=approved_at)
    for key, amt in (("CASH", "390"), ("BANK", "2200")):
        record_manual_transfer(
            db,
            from_payment_method_id=int(recv[key].id),
            to_payment_method_id=int(treas[key].id),
            amount=Decimal(amt),
            user_id=_admin_id(db),
            note=f"اعتماد وتحويل جلسة فندق #{src.id} — من استقبال",
            transfer_type=PaymentTransferType.SHIFT_HANDOFF,
            bank_ref=f"T-{uuid.uuid4().hex[:8]}",
        )
    now = datetime.now(timezone.utc)
    open_sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="لاحقة",
        status=HotelShiftStatus.OPEN,
        user_id=_admin_id(db),
        scheduled_start=now,
        scheduled_end=now + timedelta(hours=8),
        opened_at=now - timedelta(minutes=5),
        opening_cash=Decimal("470"),
        opening_bank=Decimal("0"),
        opening_note="استيعاب رصيد استقبال عند الافتتاح (كاش 470.000 / مصرف 0)",
    )
    db.add(open_sh)
    db.flush()

    cut_c, cut_b = release_reopened_leftover_from_open_shift(
        db, open_shift=open_sh, reopened_shift=src
    )

    assert cut_c == Decimal("470.000")
    assert cut_b == Decimal("0.000")
    assert open_sh.opening_cash == Decimal("0.000")
    assert f"#{src.id}" in (open_sh.opening_note or "")


def test_release_skips_shift_opened_before_approval(db):
    _fund_reception(db, cash=Decimal("500"), bank=Decimal("0"))
    now = datetime.now(timezone.utc)
    src = _closed_shift(db, cash="500", bank="0", approved_at=now)
    open_sh = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="سابقة",
        status=HotelShiftStatus.OPEN,
        user_id=_admin_id(db),
        scheduled_start=now,
        scheduled_end=now + timedelta(hours=8),
        opened_at=now - timedelta(hours=2),
        opening_cash=Decimal("200"),
        opening_bank=Decimal("0"),
        opening_note="استيعاب رصيد استقبال عند الافتتاح (كاش 200.000 / مصرف 0)",
    )
    db.add(open_sh)
    db.flush()

    assert release_reopened_leftover_from_open_shift(
        db, open_shift=open_sh, reopened_shift=src
    ) == (Decimal("0.000"), Decimal("0.000"))
    assert open_sh.opening_cash == Decimal("200.000")


def test_forward_transfers_match_exact_shift_number(db):
    recv = _fund_reception(db, cash=Decimal("100"), bank=Decimal("0"))
    treas = ensure_hotel_treasury_payment_methods(db)
    for sid in (16, 163):
        record_manual_transfer(
            db,
            from_payment_method_id=int(recv["CASH"].id),
            to_payment_method_id=int(treas["CASH"].id),
            amount=Decimal("10"),
            user_id=_admin_id(db),
            note=f"اعتماد وتحويل جلسة فندق #{sid} — من استقبال",
            transfer_type=PaymentTransferType.SHIFT_HANDOFF,
        )
    rows = _handoff_forward_transfers(db, 16)
    assert len(rows) == 1
    assert "#16 " in rows[0].note

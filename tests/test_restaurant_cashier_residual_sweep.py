"""تصفير متبقي محافظ كاشير المطعم بعد اكتمال اعتماد الجلسات."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_resto_sweep_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.payments.models import (  # noqa: E402
    PaymentMethod,
    PaymentMethodDomain,
    PaymentMethodKind,
    PaymentTransfer,
    PaymentTransferType,
)
from modules.payments.service import method_current_balance, record_manual_transfer  # noqa: E402
from modules.payments.shift_handoff_service import (  # noqa: E402
    ensure_main_treasury_payment_methods,
    sweep_restaurant_cashier_residuals_if_queue_clear,
)
from modules.pos_shifts.models import PosShift, PosShiftStatus  # noqa: E402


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


def _ensure_cashier(db, name: str, kind: PaymentMethodKind) -> PaymentMethod:
    row = db.query(PaymentMethod).filter(PaymentMethod.name_ar == name).one_or_none()
    if row is None:
        row = PaymentMethod(
            name_ar=name,
            kind=kind,
            is_active=True,
            can_receive=True,
            can_pay=True,
            can_fund=True,
            show_on_dashboard=True,
            business_domain=PaymentMethodDomain.RESTAURANT,
            sort_order=1,
        )
        db.add(row)
        db.flush()
    else:
        row.business_domain = PaymentMethodDomain.RESTAURANT
        row.can_receive = True
        row.is_active = True
        db.flush()
    return row


def _seed_cashier_in(db, cashier_id: int, amount: Decimal) -> None:
    """إيداع اختباري يتجاوز فحص الرصيد (SHIFT_HANDOFF)."""
    mains = ensure_main_treasury_payment_methods(db)
    record_manual_transfer(
        db,
        from_payment_method_id=int(mains["CASH"].id),
        to_payment_method_id=int(cashier_id),
        amount=amount,
        user_id=1,
        note="seed cashier",
        transfer_type=PaymentTransferType.SHIFT_HANDOFF,
    )


def test_sweep_moves_orphan_residual_keeps_open_shift_reserve(db):
    cash_pm = _ensure_cashier(db, "كاش", PaymentMethodKind.CASH)
    _seed_cashier_in(db, int(cash_pm.id), Decimal("500.000"))
    # جلسة مفتوحة تحتفظ بـ 120
    db.add(
        PosShift(
            user_id=1,
            status=PosShiftStatus.OPEN,
            opening_cash=Decimal("120.000"),
            opening_bank=Decimal("0"),
        )
    )
    db.flush()

    moved = sweep_restaurant_cashier_residuals_if_queue_clear(
        db, user_id=1, force=True
    )
    assert moved["cash"] == Decimal("380.000")
    assert method_current_balance(db, int(cash_pm.id)) == Decimal("120.000")
    notes = [
        (t.note or "")
        for t in db.query(PaymentTransfer).all()
        if t.from_payment_method_id == cash_pm.id
    ]
    assert any("تصفير متبقي" in n for n in notes)


def test_sweep_skipped_while_pending_handoff_exists(db, monkeypatch):
    cash_pm = _ensure_cashier(db, "كاش", PaymentMethodKind.CASH)
    _seed_cashier_in(db, int(cash_pm.id), Decimal("80.000"))
    monkeypatch.setattr(
        "modules.payments.shift_handoff_service.count_shifts_pending_handoff",
        lambda _db: 2,
    )
    moved = sweep_restaurant_cashier_residuals_if_queue_clear(db, user_id=1)
    assert moved["cash"] == Decimal("0")
    assert method_current_balance(db, int(cash_pm.id)) == Decimal("80.000")

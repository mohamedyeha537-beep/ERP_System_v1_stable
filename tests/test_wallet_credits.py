"""اختبارات أرصدة المحفظة للصرف / شارة التنبيه."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_wallet_credits_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.customers.wallet_credits import (  # noqa: E402
    payout_customer_wallet_with_receipt,
    wallet_credits_nav_badge_count,
    wallet_credits_summary,
)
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


def test_badge_counts_customers_with_wallet_credit(db) -> None:
    before = wallet_credits_nav_badge_count(db)
    c = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="له رصيد",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("50.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    assert wallet_credits_nav_badge_count(db) == before + 1
    rows, total, count = wallet_credits_summary(db)
    assert count >= 1
    assert total >= Decimal("50.000")
    assert any(r["id"] == c.id for r in rows)


def test_payout_reduces_wallet_and_badge(db) -> None:
    from modules.payments.service import (
        ensure_owner_equity_payment_methods,
        record_manual_transfer,
    )

    c = Customer(
        phone=f"092{uuid.uuid4().hex[:7]}",
        name="استرداد",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("80.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    assert methods
    cash = methods[0]
    owners = ensure_owner_equity_payment_methods(db)
    record_manual_transfer(
        db,
        from_payment_method_id=int(owners["CASH"].id),
        to_payment_method_id=int(cash.id),
        amount=Decimal("500.000"),
        user_id=None,
        note="تمويل اختبار استقبال",
    )
    db.flush()
    cust, txn, purchase = payout_customer_wallet_with_receipt(
        db,
        customer_id=int(c.id),
        amount=Decimal("30.000"),
        payment_method_id=int(cash.id),
        user_id=None,
        note="اختبار صرف",
    )
    db.flush()
    db.refresh(cust)
    assert Decimal(str(cust.wallet_balance)) == Decimal("50.000")
    assert txn.amount == Decimal("-30.000") or Decimal(str(txn.amount)) == Decimal(
        "-30.000"
    )
    assert purchase.amount == Decimal("30.000")
    assert wallet_credits_nav_badge_count(db) >= 1


def test_wallet_credits_page_renders(db) -> None:
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        r = client.get("/admin/hotel/wallet-credits")
        assert r.status_code == 200
        assert "أرصدة للصرف" in r.text
        assert "تسوية بدون تأثير على الخزائن" in r.text


def test_write_off_clears_wallet_without_moving_cash(db) -> None:
    from modules.customers.wallet_credits import write_off_wallet_credit
    from modules.payments.service import (
        ensure_hotel_reception_payment_methods,
        method_current_balance,
    )

    c = Customer(
        phone=f"093{uuid.uuid4().hex[:7]}",
        name="إقفال بدون خزينة",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("390.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    methods = ensure_hotel_reception_payment_methods(db)
    cash_id = int(methods["CASH"].id)
    before_cash = method_current_balance(db, cash_id)
    before_badge = wallet_credits_nav_badge_count(db)

    cust, txn = write_off_wallet_credit(
        db,
        customer_id=int(c.id),
        amount=Decimal("390.000"),
        reason="فائض حجز قديم غير مطلوب للعميل",
        user_id=None,
    )
    db.flush()
    db.refresh(cust)
    after_cash = method_current_balance(db, cash_id)

    assert Decimal(str(cust.wallet_balance)) == Decimal("0.000")
    assert Decimal(str(txn.amount)) == Decimal("-390.000")
    assert "بدون حركة خزينة" in (txn.note or "")
    assert after_cash == before_cash
    assert wallet_credits_nav_badge_count(db) == before_badge - 1


def test_origin_uses_credit_notes_even_if_recent_txns_are_spends(db) -> None:
    from modules.customers.service import adjust_wallet

    c = Customer(
        phone=f"095{uuid.uuid4().hex[:7]}",
        name="شركة شحن قديم",
        customer_type=CustomerType.COMPANY,
        company_name="شركة شحن قديم",
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=Decimal("500.000"),
        note="إيصال شحن محفظة — استقبال الفندق — مصرف",
    )
    for _ in range(25):
        adjust_wallet(
            db,
            customer_id=int(c.id),
            amount=Decimal("-10.000"),
            note="خصم تلقائي من المحفظة لتغطية متبقي الحجز",
        )
    db.flush()
    rows, _total, _n = wallet_credits_summary(db)
    row = next(r for r in rows if r["id"] == c.id)
    assert row["origin_kind"] == "topup"
    assert row["credit_events"]
    assert "شحن" in row["origin_label"]
    from modules.customers.service import CustomersError
    from modules.customers.wallet_credits import write_off_wallet_credit

    c = Customer(
        phone=f"094{uuid.uuid4().hex[:7]}",
        name="بدون سبب",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("10.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    with pytest.raises(CustomersError):
        write_off_wallet_credit(
            db,
            customer_id=int(c.id),
            amount=Decimal("10.000"),
            reason="  ",
        )

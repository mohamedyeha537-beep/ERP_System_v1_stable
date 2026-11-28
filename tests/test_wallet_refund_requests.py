"""طلبات استرداد محفظة محوّلة لأمين الخزينة."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_wallet_refund_req_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import (  # noqa: E402
    Customer,
    CustomerType,
    WalletRefundRequestStatus,
)
from modules.customers.service import CustomersError  # noqa: E402
from modules.customers.wallet_credits import wallet_credits_summary  # noqa: E402
from modules.customers.wallet_refund_requests import (  # noqa: E402
    available_wallet_for_payout,
    count_pending_wallet_refund_requests,
    create_wallet_refund_request,
    fulfill_wallet_refund_request,
    request_remaining,
)
from modules.payments.service import (  # noqa: E402
    PaymentsError,
    ensure_hotel_treasury_payment_methods,
    ensure_owner_equity_payment_methods,
    method_current_balance,
    record_expense,
    record_manual_transfer,
)
from modules.payments.models import PaymentMethodDomain  # noqa: E402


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


def _fund_hotel_treasury(db, amount: Decimal = Decimal("5000.000")) -> None:
    owners = ensure_owner_equity_payment_methods(db)
    hotels = ensure_hotel_treasury_payment_methods(db)
    record_manual_transfer(
        db,
        from_payment_method_id=int(owners["CASH"].id),
        to_payment_method_id=int(hotels["CASH"].id),
        amount=amount,
        user_id=None,
        note="تمويل اختبار",
    )
    db.flush()


def test_create_request_reserves_available(db) -> None:
    c = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="طلب خزينة",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("500.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    create_wallet_refund_request(
        db, customer_id=int(c.id), amount=Decimal("400.000"), note="نقص كاش"
    )
    assert count_pending_wallet_refund_requests(db) == 1
    assert available_wallet_for_payout(db, c) == Decimal("100.000")
    rows, _total, _n = wallet_credits_summary(db)
    row = next(r for r in rows if r["id"] == c.id)
    assert row["pending_treasury"] == Decimal("400.000")
    assert row["available"] == Decimal("100.000")
    assert row["awaiting_treasury"] is True
    with pytest.raises(CustomersError):
        create_wallet_refund_request(
            db, customer_id=int(c.id), amount=Decimal("150.000")
        )


def test_reject_insufficient_treasury_balance(db) -> None:
    c = Customer(
        phone=f"094{uuid.uuid4().hex[:7]}",
        name="رصيد ناقص",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("100.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    req = create_wallet_refund_request(
        db, customer_id=int(c.id), amount=Decimal("100.000")
    )
    cash = ensure_hotel_treasury_payment_methods(db)["CASH"]
    # بدون تمويل — يجب الرفض
    with pytest.raises((CustomersError, PaymentsError)):
        fulfill_wallet_refund_request(
            db,
            request_id=int(req.id),
            payment_method_id=int(cash.id),
            amount=Decimal("100.000"),
        )


def test_split_and_partial_fulfill(db) -> None:
    c = Customer(
        phone=f"092{uuid.uuid4().hex[:7]}",
        name="تقسيم",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("300.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    _fund_hotel_treasury(db, Decimal("10000.000"))
    hotels = ensure_hotel_treasury_payment_methods(db)
    owners = ensure_owner_equity_payment_methods(db)
    # تمويل المصرف من المالك مباشرة (بدون تحويل بين خزائن يفرض رقم عملية)
    record_manual_transfer(
        db,
        from_payment_method_id=int(owners["BANK"].id),
        to_payment_method_id=int(hotels["BANK"].id),
        amount=Decimal("3000.000"),
        user_id=None,
        note="تمويل مصرف اختبار",
        bank_ref="SEED-BANK-1",
    )
    db.flush()

    req = create_wallet_refund_request(
        db, customer_id=int(c.id), amount=Decimal("300.000")
    )
    # دفعة جزئية كاش فقط
    row, _c, _t = fulfill_wallet_refund_request(
        db,
        request_id=int(req.id),
        allocations=[(int(hotels["CASH"].id), Decimal("100.000"))],
    )
    assert row.status == WalletRefundRequestStatus.PENDING
    assert request_remaining(row) == Decimal("200.000")
    db.refresh(c)
    assert Decimal(str(c.wallet_balance)) == Decimal("200.000")

    # إكمال: كاش فقط (تجنب متطلبات إثبات المصرف في الوحدة)
    row2, _c2, _t2 = fulfill_wallet_refund_request(
        db,
        request_id=int(req.id),
        allocations=[
            (int(hotels["CASH"].id), Decimal("50.000")),
            (int(hotels["CASH"].id), Decimal("150.000")),
        ],
    )
    assert row2.status == WalletRefundRequestStatus.FULFILLED
    assert count_pending_wallet_refund_requests(db) == 0
    db.refresh(c)
    assert Decimal(str(c.wallet_balance)) == Decimal("0.000")


def test_owner_equity_can_go_negative(db) -> None:
    c = Customer(
        phone=f"095{uuid.uuid4().hex[:7]}",
        name="من المالك",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("50.000"),
        is_active=True,
    )
    db.add(c)
    db.flush()
    req = create_wallet_refund_request(
        db, customer_id=int(c.id), amount=Decimal("50.000")
    )
    owner = ensure_owner_equity_payment_methods(db)["CASH"]
    before = method_current_balance(db, int(owner.id))
    fulfill_wallet_refund_request(
        db,
        request_id=int(req.id),
        payment_method_id=int(owner.id),
        amount=Decimal("50.000"),
    )
    after = method_current_balance(db, int(owner.id))
    assert after == before - Decimal("50.000")


def test_wallet_credits_shows_treasury_button(db) -> None:
    c = Customer(
        phone=f"093{uuid.uuid4().hex[:7]}",
        name="زر تحويل",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=Decimal("10.000"),
        is_active=True,
    )
    db.add(c)
    db.commit()
    app = create_app()
    with TestClient(app) as client:
        client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        r = client.get("/admin/hotel/wallet-credits")
        assert r.status_code == 200
        assert "تحويل الطلب إلى أمين الخزينة" in r.text
        r2 = client.get("/pos/treasury/wallet-refunds")
        assert r2.status_code == 200
        assert "طلبات استرداد" in r2.text

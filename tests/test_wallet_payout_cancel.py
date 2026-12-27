"""إلغاء أدمن لصرف استرداد محفظة سُجّل بالخطأ."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_wallet_payout_cancel_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import Customer, CustomerType, CustomerWalletTransaction  # noqa: E402
from modules.customers.service import CustomersError  # noqa: E402
from modules.customers.wallet_credits import payout_customer_wallet_with_receipt  # noqa: E402
from modules.hotel.shift_close_rows import resolve_hotel_shift_close_expectation  # noqa: E402
from modules.hotel.shift_models import HotelShift, HotelShiftStatus  # noqa: E402
from modules.payments.models import Purchase, PurchaseKind  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_owner_equity_payment_methods,
    list_hotel_reception_collection_methods,
    method_current_balance,
    record_manual_transfer,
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


def _open_shift(db) -> HotelShift:
    opened = datetime.now(timezone.utc) - timedelta(hours=1)
    shift = HotelShift(
        property_id=1,
        shift_number=1,
        shift_name_ar="اختبار",
        status=HotelShiftStatus.OPEN,
        user_id=_admin_id(db),
        scheduled_start=opened,
        scheduled_end=opened + timedelta(hours=8),
        opened_at=opened,
        opening_cash=Decimal("0"),
        opening_bank=Decimal("0"),
    )
    db.add(shift)
    db.flush()
    return shift


def _fund_reception_cash(db, amount: Decimal) -> int:
    methods = list_hotel_reception_collection_methods(db, only_active=True)
    cash = next(m for m in methods if str(getattr(m.kind, "value", m.kind)).upper() == "CASH")
    owners = ensure_owner_equity_payment_methods(db)
    record_manual_transfer(
        db,
        from_payment_method_id=int(owners["CASH"].id),
        to_payment_method_id=int(cash.id),
        amount=amount,
        user_id=None,
        note="تمويل اختبار استقبال",
    )
    db.flush()
    return int(cash.id)


def _customer_with_wallet(db, amount: Decimal) -> Customer:
    c = Customer(
        phone=f"091{uuid.uuid4().int % 10_000_000:07d}"[:10],
        name="نزيل صرف خطأ",
        customer_type=CustomerType.INDIVIDUAL,
        wallet_balance=amount,
        is_active=True,
    )
    db.add(c)
    db.flush()
    return c


def _login(client: TestClient) -> None:
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token
    login = client.post(
        "/auth/login",
        data={
            "username": "admin",
            "password": "admin123",
            "csrf_token": token.group(1),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)


def _csrf(client: TestClient, path: str) -> str:
    page = client.get(path)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, f"csrf missing on {path}"
    return token.group(1)


def test_cancel_payout_restores_wallet_and_reception_cash(db) -> None:
    from modules.customers.wallet_payout_cancel import cancel_wallet_payout

    shift = _open_shift(db)
    cash_id = _fund_reception_cash(db, Decimal("5000.000"))
    customer = _customer_with_wallet(db, Decimal("3240.000"))
    cash_before = method_current_balance(db, cash_id)
    _activity, exp_before, _eb, _cx, _bx = resolve_hotel_shift_close_expectation(
        db, shift, repair_opening=False
    )

    _c, _txn, purchase = payout_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=Decimal("3240.000"),
        payment_method_id=cash_id,
        user_id=_admin_id(db),
        note="صرف بالخطأ",
    )
    db.flush()
    db.refresh(customer)
    assert Decimal(str(customer.wallet_balance)) == Decimal("0.000")
    _a2, exp_after_payout, _e2, _c2, _b2 = resolve_hotel_shift_close_expectation(
        db, shift, repair_opening=False
    )
    assert exp_after_payout == (exp_before - Decimal("3240.000")).quantize(Decimal("0.001"))

    cancel_wallet_payout(
        db,
        purchase_id=int(purchase.id),
        reason="الموظف قصد شحن المحفظة وليس الصرف",
        user_id=_admin_id(db),
    )
    db.flush()
    db.refresh(customer)

    assert Decimal(str(customer.wallet_balance)) == Decimal("3240.000")
    assert method_current_balance(db, cash_id) == cash_before
    assert db.get(Purchase, int(purchase.id)) is None
    spends = (
        db.query(CustomerWalletTransaction)
        .filter(CustomerWalletTransaction.customer_id == int(customer.id))
        .all()
    )
    assert any(Decimal(str(t.amount)) == Decimal("-3240.000") for t in spends)
    assert any(
        Decimal(str(t.amount)) == Decimal("3240.000")
        and "إلغاء صرف استرداد" in (t.note or "")
        for t in spends
    )
    _a3, exp_after_cancel, _e3, _c3, _b3 = resolve_hotel_shift_close_expectation(
        db, shift, repair_opening=False
    )
    assert exp_after_cancel == exp_before


def test_cancel_payout_rejects_short_reason_and_second_cancel(db) -> None:
    from modules.customers.wallet_payout_cancel import cancel_wallet_payout

    _open_shift(db)
    cash_id = _fund_reception_cash(db, Decimal("500.000"))
    customer = _customer_with_wallet(db, Decimal("80.000"))
    _c, _txn, purchase = payout_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=Decimal("30.000"),
        payment_method_id=cash_id,
        user_id=_admin_id(db),
    )
    db.flush()
    pid = int(purchase.id)
    with pytest.raises(CustomersError):
        cancel_wallet_payout(db, purchase_id=pid, reason="قصير", user_id=_admin_id(db))
    cancel_wallet_payout(
        db,
        purchase_id=pid,
        reason="إلغاء صرف مسجّل بالخطأ على المحفظة",
        user_id=_admin_id(db),
    )
    db.flush()
    with pytest.raises(CustomersError):
        cancel_wallet_payout(
            db,
            purchase_id=pid,
            reason="محاولة إلغاء ثانية لنفس الصرف",
            user_id=_admin_id(db),
        )


def test_cancel_payout_refuses_closed_shift(db) -> None:
    from modules.customers.wallet_payout_cancel import cancel_wallet_payout

    shift = _open_shift(db)
    cash_id = _fund_reception_cash(db, Decimal("400.000"))
    customer = _customer_with_wallet(db, Decimal("50.000"))
    _c, _txn, purchase = payout_customer_wallet_with_receipt(
        db,
        customer_id=int(customer.id),
        amount=Decimal("20.000"),
        payment_method_id=cash_id,
        user_id=_admin_id(db),
    )
    shift.status = HotelShiftStatus.CLOSED
    shift.closed_at = datetime.now(timezone.utc)
    db.flush()
    with pytest.raises(CustomersError, match="مسودة"):
        cancel_wallet_payout(
            db,
            purchase_id=int(purchase.id),
            reason="جلسة مقفلة لا يُلغى الصرف قبل المسودة",
            user_id=_admin_id(db),
        )
    db.refresh(customer)
    assert Decimal(str(customer.wallet_balance)) == Decimal("30.000")


def test_cancel_payout_refuses_operating_expense(db) -> None:
    from modules.customers.wallet_payout_cancel import cancel_wallet_payout

    _open_shift(db)
    cash_id = _fund_reception_cash(db, Decimal("200.000"))
    purchase = Purchase(
        payment_method_id=cash_id,
        kind=PurchaseKind.EXPENSE,
        amount=Decimal("15.000"),
        expense_category="مصروف وردية",
        note="صيانة",
        hotel_shift_id=None,
    )
    db.add(purchase)
    db.flush()
    with pytest.raises(CustomersError, match="استرداد"):
        cancel_wallet_payout(
            db,
            purchase_id=int(purchase.id),
            reason="هذا ليس صرف محفظة أصلاً هنا",
            user_id=_admin_id(db),
        )


def test_admin_pages_show_cancel_wallet_payout_option(db) -> None:
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            shift = _open_shift(session)
            cash_id = _fund_reception_cash(session, Decimal("900.000"))
            customer = _customer_with_wallet(session, Decimal("120.000"))
            _c, _txn, purchase = payout_customer_wallet_with_receipt(
                session,
                customer_id=int(customer.id),
                amount=Decimal("120.000"),
                payment_method_id=cash_id,
                user_id=_admin_id(session),
            )
            session.commit()
            pid = int(purchase.id)
            sid = int(shift.id)

        _login(client)
        credits = client.get("/admin/hotel/wallet-credits")
        assert credits.status_code == 200
        assert "إلغاء صرف" in credits.text
        assert f"/admin/hotel/wallet-payouts/{pid}/cancel" in credits.text

        shift_page = client.get("/admin/hotel/shift")
        assert shift_page.status_code == 200
        assert f"/admin/hotel/wallet-payouts/{pid}/cancel" in shift_page.text

        report = client.get(f"/admin/hotel/shift/{sid}/report")
        assert report.status_code == 200
        assert f"/admin/hotel/wallet-payouts/{pid}/cancel" in report.text

        token = _csrf(client, "/admin/hotel/wallet-credits")
        posted = client.post(
            f"/admin/hotel/wallet-payouts/{pid}/cancel",
            data={
                "csrf_token": token,
                "reason": "الموظف قصد شحن المحفظة وليس صرف الاسترداد",
                "next": "/admin/hotel/wallet-credits",
            },
            follow_redirects=False,
        )
        assert posted.status_code in (302, 303)
        with Session() as session:
            restored = session.get(Customer, int(customer.id))
            assert restored is not None
            assert Decimal(str(restored.wallet_balance)) == Decimal("120.000")
            assert session.get(Purchase, pid) is None
    _fresh_db()

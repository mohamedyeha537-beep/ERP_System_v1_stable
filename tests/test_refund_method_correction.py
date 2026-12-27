"""تصحيح وسيلة رد المرتجع بعد التسجيل (كاش ↔ مصرف)."""
from __future__ import annotations

import re
import secrets
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from infra.config import get_settings
from infra.db import get_session_factory, reset_engine
from modules.authz.models import User
from modules.payments.models import (
    PaymentMethod,
    PaymentMethodDomain,
    PaymentMethodKind,
    PaymentTransfer,
    RefundPayment,
)
from modules.payments.service import (
    PaymentsError,
    correct_refund_payment_method,
    payment_method_balances_map,
    record_refund_payment,
)
from modules.refunds.models import SaleReturn, SaleReturnStatus, SaleReturnType
from modules.sales.models import Sale, SaleStatus

AMOUNT = Decimal("73.000")


@pytest.fixture
def world(tmp_path, monkeypatch):
    password = secrets.token_urlsafe(24)
    for key, value in {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'pos.db').as_posix()}",
        "DEFAULT_ADMIN_USERNAME": "testadmin",
        "DEFAULT_ADMIN_PASSWORD": password,
        "SECRET_KEY": secrets.token_hex(32),
        "APP_ENV": "test",
        "RUN_BACKGROUND_JOBS": "false",
        "SESSION_HTTPS_ONLY": "false",
        "SYNC_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    reset_engine()
    get_settings.cache_clear()
    from app.main import create_app

    try:
        with TestClient(create_app()) as client:
            factory = get_session_factory()
            with factory.begin() as db:
                uid = db.scalar(select(User.id).where(User.username == "testadmin"))
                cash = PaymentMethod(
                    name_ar="test-cash",
                    kind=PaymentMethodKind.CASH,
                    is_active=True,
                    business_domain=PaymentMethodDomain.RESTAURANT,
                    can_receive=True,
                    can_pay=True,
                    can_fund=False,
                )
                bank = PaymentMethod(
                    name_ar="test-bank",
                    kind=PaymentMethodKind.BANK,
                    is_active=True,
                    business_domain=PaymentMethodDomain.RESTAURANT,
                    can_receive=True,
                    can_pay=True,
                    can_fund=False,
                )
                db.add_all([cash, bank])
                db.flush()
                sale = Sale(status=SaleStatus.COMPLETED, total=AMOUNT)
                db.add(sale)
                db.flush()
                sr = SaleReturn(
                    original_sale_id=sale.id,
                    return_type=SaleReturnType.FULL,
                    status=SaleReturnStatus.POSTED,
                    total=AMOUNT,
                    refund_payment_method_id=bank.id,
                    created_by_id=uid,
                )
                db.add(sr)
                db.flush()
                rp = record_refund_payment(
                    db,
                    sale_return_id=sr.id,
                    payment_method_id=bank.id,
                    amount=AMOUNT,
                    user_id=uid,
                    note="test",
                )
                ids = (uid, sale.id, sr.id, rp.id, cash.id, bank.id)
            yield client, password, factory, ids
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_correct_refund_moves_wallet_balance_without_transfer(world):
    _client, _password, factory, ids = world
    uid, _sale_id, sr_id, rp_id, cash_id, bank_id = ids
    with factory.begin() as db:
        before = payment_method_balances_map(db)
        # رد من المصرف يقلّل رصيد المصرف
        assert before.get(bank_id, Decimal("0")) == -AMOUNT
        correct_refund_payment_method(
            db, sr_id, cash_id, user_id=uid
        )
        after = payment_method_balances_map(db)
        assert after.get(cash_id, Decimal("0")) == -AMOUNT
        assert after.get(bank_id, Decimal("0")) == Decimal("0")
        assert db.scalar(select(func.count()).select_from(PaymentTransfer)) == 0
        rp = db.get(RefundPayment, rp_id)
        sr = db.get(SaleReturn, sr_id)
        assert rp is not None and int(rp.payment_method_id) == cash_id
        assert sr is not None and int(sr.refund_payment_method_id) == cash_id


def test_correct_refund_rejects_same_method(world):
    _client, _password, factory, ids = world
    uid, _sale_id, sr_id, _rp_id, _cash_id, bank_id = ids
    with factory.begin() as db:
        with pytest.raises(PaymentsError):
            correct_refund_payment_method(db, sr_id, bank_id, user_id=uid)


def test_admin_http_change_refund_method(world):
    client, password, factory, ids = world
    _uid, sale_id, sr_id, _rp_id, cash_id, _bank_id = ids
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)[1]
    login = client.post(
        "/auth/login",
        data={
            "username": "testadmin",
            "password": password,
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)
    detail = client.get(f"/refunds/sale/{sale_id}")
    assert detail.status_code == 200
    token2 = re.search(r'name="csrf_token"\s+value="([^"]+)"', detail.text)[1]
    r = client.post(
        f"/refunds/return/{sr_id}/change-payment",
        data={"payment_method_id": str(cash_id), "csrf_token": token2},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert f"/refunds/sale/{sale_id}" in (r.headers.get("location") or "")
    with factory() as db:
        sr = db.get(SaleReturn, sr_id)
        assert sr is not None
        assert int(sr.refund_payment_method_id) == cash_id

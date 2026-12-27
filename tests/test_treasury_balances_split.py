"""أرصدة رسائل الخزينة: كاش / عهدة كاش / مصرف / عهدة مصرف منفصلة."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.notifications.treasury_hooks import treasury_balances_payload
from modules.payments.models import PaymentMethodDomain, PaymentMethodKind


def _row(name: str, kind: PaymentMethodKind, domain, net: str):
    method = SimpleNamespace(
        name_ar=name,
        kind=kind,
        business_domain=domain,
        gl_account=None,
    )
    return SimpleNamespace(method=method, net=Decimal(net))


def test_treasury_balances_payload_separates_cash_custody_and_bank(monkeypatch):
    rows = [
        _row("خزينة كاش مطعم", PaymentMethodKind.CASH, PaymentMethodDomain.RESTAURANT, "100"),
        _row(
            "عهدة مشتريات — مطعم — كاش",
            PaymentMethodKind.CASH,
            PaymentMethodDomain.RESTAURANT,
            "25",
        ),
        _row("مصرف مطعم", PaymentMethodKind.BANK, PaymentMethodDomain.RESTAURANT, "200"),
        _row(
            "عهدة مشتريات — مطعم — مصرف",
            PaymentMethodKind.BANK,
            PaymentMethodDomain.RESTAURANT,
            "40",
        ),
        _row("خزينة كاش فندق", PaymentMethodKind.CASH, PaymentMethodDomain.HOTEL, "50"),
        _row(
            "عهدة مشتريات — فندق — كاش",
            PaymentMethodKind.CASH,
            PaymentMethodDomain.HOTEL,
            "10",
        ),
        _row("مصرف فندق", PaymentMethodKind.BANK, PaymentMethodDomain.HOTEL, "80"),
        _row(
            "عهدة مشتريات — فندق — مصرف",
            PaymentMethodKind.BANK,
            PaymentMethodDomain.HOTEL,
            "15",
        ),
    ]
    monkeypatch.setattr(
        "modules.payments.service.wallet_breakdown",
        lambda *_a, **_k: rows,
    )
    monkeypatch.setattr(
        "modules.payments.service.is_purchase_custody_payment_method",
        lambda pm: "عهدة" in (pm.name_ar or ""),
    )

    out = treasury_balances_payload(MagicMock())

    assert out["restaurant_cash_balance"] == "100.000"
    assert out["restaurant_cash_custody_balance"] == "25.000"
    assert out["restaurant_bank_balance"] == "200.000"
    assert out["restaurant_bank_custody_balance"] == "40.000"
    assert out["hotel_cash_balance"] == "50.000"
    assert out["hotel_cash_custody_balance"] == "10.000"
    assert out["hotel_bank_balance"] == "80.000"
    assert out["hotel_bank_custody_balance"] == "15.000"
    # الإجماليات الرئيسية لا تضم العهدة
    assert out["cash_balance"] == "150.000"
    assert out["cash_custody_balance"] == "35.000"
    assert out["bank_balance"] == "280.000"
    assert out["bank_custody_balance"] == "55.000"


def test_seed_treasury_balance_block_has_four_buckets():
    from modules.notifications.seed import _TREASURY_BALANCES_BLOCK

    assert "{cash_custody_balance}" in _TREASURY_BALANCES_BLOCK
    assert "{bank_custody_balance}" in _TREASURY_BALANCES_BLOCK
    assert "خزينة كاش" in _TREASURY_BALANCES_BLOCK
    assert "عهدة مصرف" in _TREASURY_BALANCES_BLOCK

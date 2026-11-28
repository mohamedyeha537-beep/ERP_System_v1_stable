"""ائتمان الشركة مفعّل افتراضياً بحد 5000 حتى لا يتوقف طلب أو حجز."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from modules.customers.company_credit import (
    DEFAULT_COMPANY_CREDIT_LIMIT,
    CompanyCreditError,
    assert_company_can_accept_debt,
    company_debt_capacity_remaining,
    effective_company_credit,
)
from modules.customers.service import company_spendable_balance, company_wallet_floor


def _company(**kwargs):
    data = {
        "customer_type": "COMPANY",
        "allow_company_credit": False,
        "company_credit_limit": Decimal("0"),
        "wallet_balance": Decimal("0"),
    }
    data.update(kwargs)
    return SimpleNamespace(**data)


def test_unset_company_credit_defaults_to_5000():
    enabled, limit = effective_company_credit(_company())
    assert enabled is True
    assert limit == DEFAULT_COMPANY_CREDIT_LIMIT
    assert limit == Decimal("5000.000")


def test_custom_limit_is_kept():
    enabled, limit = effective_company_credit(
        _company(allow_company_credit=True, company_credit_limit=Decimal("12000"))
    )
    assert enabled is True
    assert limit == Decimal("12000.000")


def test_explicit_off_with_saved_limit_stays_off():
    enabled, limit = effective_company_credit(
        _company(allow_company_credit=False, company_credit_limit=Decimal("8000"))
    )
    assert enabled is False
    assert limit == Decimal("8000.000")


def test_individual_has_no_default_credit():
    enabled, limit = effective_company_credit(
        SimpleNamespace(
            customer_type="INDIVIDUAL",
            allow_company_credit=False,
            company_credit_limit=Decimal("0"),
            wallet_balance=Decimal("40"),
        )
    )
    assert enabled is False
    assert limit == Decimal("0")
    person = SimpleNamespace(
        customer_type="INDIVIDUAL",
        allow_company_credit=False,
        company_credit_limit=Decimal("0"),
        wallet_balance=Decimal("40"),
    )
    assert company_spendable_balance(person) == Decimal("40.000")
    assert company_wallet_floor(person) == Decimal("0")


def test_unset_company_can_accept_a_charge(monkeypatch):
    company = _company(wallet_balance=Decimal("0"))
    monkeypatch.setattr(
        "modules.customers.company_credit.company_hotel_exposure",
        lambda db, customer, exclude_booking_id=None: Decimal("0"),
    )
    assert company_spendable_balance(company) == Decimal("5000.000")
    assert company_wallet_floor(company) == Decimal("-5000.000")
    assert company_debt_capacity_remaining(None, company) == Decimal("5000.000")
    assert_company_can_accept_debt(None, company, Decimal("150"))


def test_charge_over_default_limit_is_refused(monkeypatch):
    company = _company()
    monkeypatch.setattr(
        "modules.customers.company_credit.company_hotel_exposure",
        lambda db, customer, exclude_booking_id=None: Decimal("4900"),
    )
    with pytest.raises(CompanyCreditError):
        assert_company_can_accept_debt(None, company, Decimal("200"))

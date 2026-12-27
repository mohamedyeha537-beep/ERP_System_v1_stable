"""سياسة الدفع عند التسكين — سماح بدون دفع / عربون الحجز / كامل القيمة."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from modules.hotel.booking_service import (
    BookingError,
    assert_checkin_payment_met,
    checkin_payment_policy_label,
    get_checkin_payment_policy,
    parse_checkin_payment_policy,
)


def _patch_checkin_policy(monkeypatch, *, policy: str, prepay_pct: int = 0):
    from modules.settings import service as settings_svc

    store = {
        "hotel_checkin_payment_policy": policy,
        "hotel_booking_prepayment_mode": "percent",
        "hotel_booking_prepayment_percent": str(prepay_pct),
        "hotel_booking_prepayment_shortfall_fixed": "0",
    }

    def fake_get(db, key, default=""):
        return store.get(key, default)

    monkeypatch.setattr(settings_svc, "get_setting", fake_get)
    monkeypatch.setattr("modules.settings.service.get_setting", fake_get)
    return SimpleNamespace()


def _guest_booking(*, paid: str, due: str = "1000.000"):
    return SimpleNamespace(
        company_customer_id=None,
        guest_type="INDIVIDUAL",
        booking_payer="GUEST",
        paid_amount=Decimal(paid),
        accommodation_total=Decimal(due),
        discount_amount=Decimal("0"),
        total_amount=Decimal(due),
    )


def test_parse_checkin_payment_policy():
    assert parse_checkin_payment_policy("allow_unpaid") == "allow_unpaid"
    assert parse_checkin_payment_policy("require_full") == "require_full"
    assert parse_checkin_payment_policy("follow_prepay") == "follow_prepay"
    assert parse_checkin_payment_policy("bogus") == "follow_prepay"
    assert parse_checkin_payment_policy(None) == "follow_prepay"


def test_allow_unpaid_skips_payment_gate(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="allow_unpaid", prepay_pct=100)
    booking = _guest_booking(paid="0")
    assert_checkin_payment_met(db, booking)  # no raise


def test_require_full_blocks_partial_payment(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="require_full")
    booking = _guest_booking(paid="500", due="1000.000")
    with pytest.raises(BookingError, match="كامل|التسكين"):
        assert_checkin_payment_met(db, booking)


def test_require_full_allows_when_paid(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="require_full")
    booking = _guest_booking(paid="1000", due="1000.000")
    assert_checkin_payment_met(db, booking)


def test_follow_prepay_uses_booking_minimum(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="follow_prepay", prepay_pct=50)
    booking = _guest_booking(paid="400", due="1000.000")
    with pytest.raises(BookingError):
        assert_checkin_payment_met(db, booking)
    booking_ok = _guest_booking(paid="500", due="1000.000")
    assert_checkin_payment_met(db, booking_ok)


def test_company_account_exempt_from_require_full(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="require_full")
    booking = SimpleNamespace(
        company_customer_id=9,
        guest_type="COMPANY",
        booking_payer="COMPANY",
        paid_amount=Decimal("0"),
        accommodation_total=Decimal("1000"),
        discount_amount=Decimal("0"),
        total_amount=Decimal("1000"),
    )
    assert_checkin_payment_met(db, booking)


def test_policy_label(monkeypatch):
    db = _patch_checkin_policy(monkeypatch, policy="require_full")
    assert "كامل" in checkin_payment_policy_label(db)
    assert get_checkin_payment_policy(db) == "require_full"

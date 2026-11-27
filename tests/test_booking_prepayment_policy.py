"""سياسة الحد الأدنى للدفع عند الحجز — نسبة أو نقص ثابت."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from modules.hotel.booking_service import (
    BookingError,
    required_prepayment_amount,
    validate_booking_prepayment,
)


def _patch_settings(monkeypatch, *, mode: str, pct: int = 100, fixed: str = "0"):
    from modules.hotel import booking_service as bs
    from modules.settings import service as settings_svc

    store = {
        "hotel_booking_prepayment_mode": mode,
        "hotel_booking_prepayment_percent": str(pct),
        "hotel_booking_prepayment_shortfall_fixed": str(fixed),
    }

    def fake_get(db, key, default=""):
        return store.get(key, default)

    monkeypatch.setattr(settings_svc, "get_setting", fake_get)
    # أيضاً عبر الاستيراد المحلي داخل الدوال
    monkeypatch.setattr(
        "modules.settings.service.get_setting",
        fake_get,
    )
    return SimpleNamespace()  # dummy db


def test_required_amount_percent_90(monkeypatch):
    db = _patch_settings(monkeypatch, mode="percent", pct=90)
    due = Decimal("690.000")
    assert required_prepayment_amount(db, due=due) == Decimal("621.000")


def test_required_amount_shortfall_fixed(monkeypatch):
    db = _patch_settings(monkeypatch, mode="shortfall_fixed", fixed="70")
    due = Decimal("690.000")
    assert required_prepayment_amount(db, due=due) == Decimal("620.000")


def test_validate_accepts_within_shortfall(monkeypatch):
    db = _patch_settings(monkeypatch, mode="shortfall_fixed", fixed="70")
    from modules.hotel import booking_service as bs

    monkeypatch.setattr(
        bs,
        "booking_amount_due",
        lambda *a, **k: Decimal("690.000"),
    )
    out = validate_booking_prepayment(
        db,
        amount=Decimal("620"),
        payment_method_id="1",
        room_type_id=1,
        check_in=date.today(),
        check_out=date.today() + timedelta(days=1),
    )
    assert out == Decimal("690.000")


def test_validate_rejects_below_minimum(monkeypatch):
    db = _patch_settings(monkeypatch, mode="percent", pct=90)
    from modules.hotel import booking_service as bs

    monkeypatch.setattr(
        bs,
        "booking_amount_due",
        lambda *a, **k: Decimal("690.000"),
    )
    with pytest.raises(BookingError) as ei:
        validate_booking_prepayment(
            db,
            amount=Decimal("500"),
            payment_method_id="1",
            room_type_id=1,
            check_in=date.today(),
            check_out=date.today() + timedelta(days=1),
        )
    msg = str(ei.value)
    assert "90%" in msg or "621" in msg


def test_required_amount_percent_zero_allows_no_deposit(monkeypatch):
    db = _patch_settings(monkeypatch, mode="percent", pct=0)
    assert required_prepayment_amount(db, due=Decimal("690.000")) == Decimal("0")


def test_validate_accepts_zero_deposit_when_policy_is_zero(monkeypatch):
    db = _patch_settings(monkeypatch, mode="percent", pct=0)
    from modules.hotel import booking_service as bs

    monkeypatch.setattr(
        bs,
        "booking_amount_due",
        lambda *a, **k: Decimal("690.000"),
    )
    out = validate_booking_prepayment(
        db,
        amount=Decimal("0"),
        payment_method_id="",
        room_type_id=1,
        check_in=date.today(),
        check_out=date.today() + timedelta(days=1),
    )
    assert out == Decimal("690.000")

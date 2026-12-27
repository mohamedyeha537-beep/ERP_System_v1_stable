"""تصفية فروقات العجز حسب نطاق المطعم/الفندق."""
from __future__ import annotations

from types import SimpleNamespace

from modules.payments.shift_variance_models import ShiftVarianceSource
from modules.payments.shift_variances import variance_belongs_to_domain


def test_restaurant_scope_hides_hotel_variances() -> None:
    hotel = SimpleNamespace(
        source_type=ShiftVarianceSource.HOTEL_TREASURY,
        hotel_shift_id=12,
        pos_shift_id=None,
    )
    pos = SimpleNamespace(
        source_type=ShiftVarianceSource.POS_TREASURY,
        hotel_shift_id=None,
        pos_shift_id=44,
    )
    assert variance_belongs_to_domain(hotel, "restaurant") is False
    assert variance_belongs_to_domain(pos, "restaurant") is True
    assert variance_belongs_to_domain(hotel, "hotel") is True
    assert variance_belongs_to_domain(pos, "hotel") is False


def test_both_scope_shows_all() -> None:
    hotel = SimpleNamespace(
        source_type=ShiftVarianceSource.HOTEL_CLOSE,
        hotel_shift_id=1,
        pos_shift_id=None,
    )
    assert variance_belongs_to_domain(hotel, None) is True


def test_router_passes_domain_into_list() -> None:
    from pathlib import Path

    text = Path("modules/payments/shift_variances_router.py").read_text(encoding="utf-8")
    assert "resolve_finance_domain" in text
    assert "list_shift_variances(db, status=st, domain=domain)" in text
    assert "count_pending_variances(db, domain=domain)" in text

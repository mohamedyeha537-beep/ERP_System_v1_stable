"""اختبار خصم/إعفاء أدمن على ليالٍ محددة."""
from __future__ import annotations

from decimal import Decimal

import pytest

from modules.hotel.admin_price_override import compute_admin_stay_override


def test_free_one_night_of_three():
    ov = compute_admin_stay_override(
        catalog_rate=Decimal("490"),
        stay_nights=3,
        mode="free_nights",
        apply_nights=1,
        special_rate=0,
    )
    assert ov.admin_discount == Decimal("490.000")
    assert ov.charged_total == Decimal("980.000")


def test_free_all_booking():
    ov = compute_admin_stay_override(
        catalog_rate=Decimal("490"),
        stay_nights=1,
        mode="free_all",
        apply_nights=1,
        special_rate=999,
    )
    assert ov.special_rate == Decimal("0.000")
    assert ov.admin_discount == Decimal("490.000")
    assert ov.charged_total == Decimal("0.000")


def test_special_rate_two_nights():
    ov = compute_admin_stay_override(
        catalog_rate=Decimal("490"),
        stay_nights=3,
        mode="special",
        apply_nights=2,
        special_rate=Decimal("10"),
    )
    # خصم = (490-10)*2 = 960
    assert ov.admin_discount == Decimal("960.000")
    assert ov.charged_total == Decimal("510.000")


def test_zero_special_equals_free_nights():
    ov = compute_admin_stay_override(
        catalog_rate=Decimal("490"),
        stay_nights=2,
        mode="special",
        apply_nights=1,
        special_rate=0,
    )
    assert ov.admin_discount == Decimal("490.000")


def test_rejects_more_nights_than_stay():
    with pytest.raises(ValueError):
        compute_admin_stay_override(
            catalog_rate=Decimal("100"),
            stay_nights=2,
            mode="free_nights",
            apply_nights=5,
            special_rate=0,
        )

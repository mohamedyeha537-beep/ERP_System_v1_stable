"""عرض نقاط الولاء بلا أصفار عشرية حتى لا تُقرأ 1.000 كألف."""

from __future__ import annotations

from decimal import Decimal

from modules.customers.service import (
    format_loyalty_money_display,
    format_loyalty_points_display,
    format_loyalty_points_signed,
)


def test_loyalty_points_drop_trailing_zeros():
    assert format_loyalty_points_display(Decimal("1.000")) == "1"
    assert format_loyalty_points_display(Decimal("50.000")) == "50"
    assert format_loyalty_points_display("1000.000") == "1000"
    assert format_loyalty_points_display(0) == "0"
    assert format_loyalty_points_display(Decimal("-3.000")) == "-3"


def test_loyalty_points_signed():
    assert format_loyalty_points_signed(Decimal("1.000")) == "+1"
    assert format_loyalty_points_signed(Decimal("-5.000")) == "-5"
    assert format_loyalty_points_signed(0) == "0"


def test_loyalty_money_strips_zeros():
    assert format_loyalty_money_display(Decimal("1.000")) == "1"
    assert format_loyalty_money_display(Decimal("0.100")) == "0.1"
    assert format_loyalty_money_display(Decimal("12.500")) == "12.5"

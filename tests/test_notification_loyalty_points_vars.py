"""نقاط الولاء في متغيرات قوالب الإشعارات يجب أن تظهر كأعداد صحيحة فقط."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

from modules.notifications.service import NotificationService


def test_template_vars_loyalty_points_are_whole_numbers():
    db = MagicMock()
    vars_out = NotificationService._template_vars(
        db,
        {
            "points": Decimal("20.000"),
            "earned_points": Decimal("7.000"),
            "balance": Decimal("154.000"),
            "buyer_points": Decimal("25.000"),
            "referrer_points": Decimal("50.000"),
            "points_value": "2.000",
        },
        event_key="loyalty.points_earned",
    )
    assert vars_out["points"] == "20"
    assert vars_out["earned_points"] == "7"
    assert vars_out["balance"] == "154"
    assert vars_out["buyer_points"] == "25"
    assert vars_out["referrer_points"] == "50"
    # القيم المالية تبقى كما هي (ليست نقاطاً)
    assert vars_out["points_value"] == "2.000"


def test_template_vars_non_loyalty_balance_not_forced_to_int():
    db = MagicMock()
    vars_out = NotificationService._template_vars(
        db,
        {"balance": "12.5", "product_name": "سكر"},
        event_key="inventory.low_stock",
    )
    assert vars_out["balance"] == "12.5"

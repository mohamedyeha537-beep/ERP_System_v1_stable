"""ملخص مطالبة المطعم للفندق بوجبات الشقق والإفطار."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from modules.hotel.settle_index import MealClaimSummary, load_meal_claim_summary


def test_load_meal_claim_summary_splits_guest_and_breakfast():
    guest = SimpleNamespace(outstanding=Decimal("62"), is_breakfast=False)
    bf = SimpleNamespace(outstanding=Decimal("360"), is_breakfast=True)
    by_room = {102: [guest], 201: [bf]}

    with patch(
        "modules.hotel.settle_index.load_settle_index",
        return_value=(by_room, {}, [], Decimal("0")),
    ):
        summary = load_meal_claim_summary(object())

    assert isinstance(summary, MealClaimSummary)
    assert summary.guest_total == Decimal("62.000")
    assert summary.breakfast_total == Decimal("360.000")
    assert summary.all_total == Decimal("422.000")
    assert summary.guest_count == 1
    assert summary.breakfast_count == 1


def test_load_meal_claim_summary_adds_unlinked_to_guest():
    by_room = {
        1: [SimpleNamespace(outstanding=Decimal("10"), is_breakfast=False)],
    }
    with patch(
        "modules.hotel.settle_index.load_settle_index",
        return_value=(by_room, {}, [], Decimal("5")),
    ):
        summary = load_meal_claim_summary(object())

    assert summary.guest_total == Decimal("15.000")
    assert summary.all_total == Decimal("15.000")

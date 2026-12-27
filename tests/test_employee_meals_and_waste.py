"""وجبات الموظفين (وسم/عكس) وتقرير الهالك."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from modules.hr.meal_allowance import (
    adjust_employee_meal_for_refund,
    period_meal_report,
    record_employee_meal_for_sale,
    reverse_employee_meal_for_sale,
)
from modules.inventory.waste_report import waste_movements_report


def test_record_employee_meal_creates_row_with_zero_cover():
    db = MagicMock()
    db.scalar.return_value = None  # no existing redemption, then wallet
    wallet = SimpleNamespace(id=3, period_label="2026-12")
    created = {}

    def _add(obj):
        created["row"] = obj
        obj.id = 99

    db.add.side_effect = _add

    with (
        patch(
            "modules.hr.meal_allowance.get_employee_wallet", return_value=wallet
        ),
        patch("modules.hr.meal_allowance.ensure_meal_wallet") as ensure_w,
    ):
        row = record_employee_meal_for_sale(
            db,
            employee_id=1,
            sale_id=50,
            sale_total=Decimal("12.000"),
            covered_amount=Decimal("0"),
            personal_amount=Decimal("12.000"),
            created_by_id=7,
        )
    ensure_w.assert_not_called()
    assert created["row"].covered_amount == Decimal("0")
    assert created["row"].personal_amount == Decimal("12.000")
    assert created["row"].sale_id == 50
    assert row is created["row"]


def test_reverse_employee_meal_deletes_redemption_and_expense():
    db = MagicMock()
    redemption = SimpleNamespace(
        id=1, sale_id=50, covered_amount=Decimal("5"), employee_id=2
    )
    expense = SimpleNamespace(id=9)
    db.scalar.side_effect = [redemption, expense]
    assert reverse_employee_meal_for_sale(db, 50) is True
    assert db.delete.call_count == 2


def test_adjust_refund_full_reverses():
    db = MagicMock()
    redemption = SimpleNamespace(
        id=1,
        sale_id=50,
        sale_total=Decimal("10"),
        covered_amount=Decimal("10"),
        personal_amount=Decimal("0"),
        employee_id=2,
        created_by_id=1,
    )
    with patch(
        "modules.hr.meal_allowance.reverse_employee_meal_for_sale", return_value=True
    ) as rev:
        db.scalar.return_value = redemption
        ok = adjust_employee_meal_for_refund(db, 50, refund_total=Decimal("10"))
    assert ok is True
    rev.assert_called_once_with(db, 50)


def test_period_meal_report_sums(monkeypatch):
    db = MagicMock()
    wallet = SimpleNamespace(id=1, allowance_amount=Decimal("100"), employee_id=1)
    red = SimpleNamespace(
        covered_amount=Decimal("20"),
        personal_amount=Decimal("5"),
        id=1,
    )
    db.scalars.side_effect = [
        MagicMock(all=lambda: [wallet]),
        MagicMock(all=lambda: [red]),
    ]
    with patch("modules.hr.meal_allowance.wallet_spent", return_value=Decimal("20")):
        report = period_meal_report(db, period_label="2026-12")
    assert report.covered_total == Decimal("20.000")
    assert report.personal_total == Decimal("5.000")
    assert report.sale_count == 1


def test_waste_report_aggregates_costs():
    db = MagicMock()
    from datetime import datetime, timezone

    from modules.inventory.models import StockMovementType

    mv = SimpleNamespace(
        id=1,
        product_id=10,
        warehouse_id=1,
        quantity=Decimal("-2"),
        reason_label="تلف / مخربة",
        note=None,
        created_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
        movement_type=StockMovementType.WASTE,
    )
    db.scalars.return_value = MagicMock(all=lambda: [mv])
    db.get.return_value = SimpleNamespace(name_ar="طماطم")
    with (
        patch(
            "modules.reporting.queries.avg_unit_cost_per_product",
            return_value={10: Decimal("3")},
        ),
        patch(
            "modules.inventory.waste_report.fallback_unit_cost",
            return_value=Decimal("3"),
        ),
    ):
        summary = waste_movements_report(
            db,
            date_from=date(2026, 12, 14),
            date_to=date(2026, 12, 14),
        )
    assert summary.movement_count == 1
    assert summary.quantity_total == Decimal("2.000")
    assert summary.cost_total == Decimal("6.000")
    assert summary.by_reason[0][0] == "تلف / مخربة"

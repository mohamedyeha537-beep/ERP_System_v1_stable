"""نواقص المنتجات النهائية — كم يمكن تكوين وأي مكوّن يحدّ الإنتاج."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_analyze_final_buildable_bottleneck_and_low_flag():
    from modules.inventory.buildable import analyze_final_buildable

    db = MagicMock()
    final = SimpleNamespace(
        id=10,
        name_ar="برجر",
        kind=SimpleNamespace(value="FINAL_SELLABLE"),
        is_active=True,
    )
    beef = SimpleNamespace(
        id=1, name_ar="لحم", unit="كغ", reorder_level=Decimal("2")
    )
    bun = SimpleNamespace(
        id=2, name_ar="خبز", unit="قطعة", reorder_level=Decimal("10")
    )

    def _get(model, pid):
        return {10: final, 1: beef, 2: bun}.get(pid)

    db.get.side_effect = lambda model, pid: _get(model, pid)

    with (
        patch(
            "modules.inventory.buildable.product_has_recipe",
            return_value=True,
        ),
        patch(
            "modules.inventory.buildable.expand_bom_requirements",
            return_value={
                1: Decimal("0.1500"),  # لحم لكل برجر
                2: Decimal("1.0000"),  # خبز لكل برجر
            },
        ),
        patch(
            "modules.inventory.buildable.get_balance",
            side_effect=lambda _db, pid, _wid: {
                1: Decimal("1.500"),  # يكفي 10 برجر، فوق حد التنبيه؟ 1.5 <= 2 → low
                2: Decimal("25"),  # يكفي 25
            }[pid],
        ),
    ):
        report = analyze_final_buildable(db, 10, warehouse_id=1)

    assert report is not None
    assert report.max_buildable == Decimal("10")
    assert report.limiting_component_id == 1
    assert report.has_shortage is True
    low_names = {c.name_ar for c in report.components if c.is_low}
    assert "لحم" in low_names
    assert report.components[0].is_limiting is True


def test_analyze_final_returns_none_without_recipe():
    from modules.inventory.buildable import analyze_final_buildable

    db = MagicMock()
    with patch(
        "modules.inventory.buildable.product_has_recipe", return_value=False
    ):
        assert analyze_final_buildable(db, 99, warehouse_id=1) is None


def test_final_shortage_reports_only_at_risk():
    from modules.inventory.buildable import (
        ComponentBuildStatus,
        FinalBuildableReport,
        final_shortage_reports,
    )

    ok = FinalBuildableReport(
        product_id=1,
        name_ar="آمن",
        max_buildable=Decimal("50"),
        limiting_component_id=None,
        limiting_name=None,
        components=[],
        has_shortage=False,
    )
    risk = FinalBuildableReport(
        product_id=2,
        name_ar="ناقص",
        max_buildable=Decimal("3"),
        limiting_component_id=9,
        limiting_name="صلصة",
        components=[
            ComponentBuildStatus(
                product_id=9,
                name_ar="صلصة",
                unit="لتر",
                balance=Decimal("0.5"),
                need_per_unit=Decimal("0.1"),
                reorder_level=Decimal("1"),
                can_make=Decimal("5"),
                is_low=True,
                is_out=False,
                is_limiting=True,
            )
        ],
        has_shortage=True,
    )
    with patch(
        "modules.inventory.buildable.list_final_buildable_reports",
        return_value=[ok, risk],
    ):
        rows = final_shortage_reports(MagicMock(), warehouse_id=1)
    assert len(rows) == 1
    assert rows[0].name_ar == "ناقص"


def test_affected_finals_map_from_reports():
    from modules.inventory.buildable import (
        ComponentBuildStatus,
        FinalBuildableReport,
        affected_finals_by_component,
    )

    reports = [
        FinalBuildableReport(
            product_id=10,
            name_ar="برجر",
            max_buildable=Decimal("2"),
            limiting_component_id=1,
            limiting_name="لحم",
            components=[
                ComponentBuildStatus(
                    product_id=1,
                    name_ar="لحم",
                    unit="كغ",
                    balance=Decimal("1"),
                    need_per_unit=Decimal("0.2"),
                    reorder_level=Decimal("2"),
                    can_make=Decimal("5"),
                    is_low=True,
                    is_out=False,
                    is_limiting=True,
                )
            ],
            has_shortage=True,
        ),
        FinalBuildableReport(
            product_id=11,
            name_ar="شيش",
            max_buildable=Decimal("1"),
            limiting_component_id=1,
            limiting_name="لحم",
            components=[
                ComponentBuildStatus(
                    product_id=1,
                    name_ar="لحم",
                    unit="كغ",
                    balance=Decimal("1"),
                    need_per_unit=Decimal("0.3"),
                    reorder_level=Decimal("2"),
                    can_make=Decimal("3"),
                    is_low=True,
                    is_out=False,
                    is_limiting=True,
                )
            ],
            has_shortage=True,
        ),
    ]
    m = affected_finals_by_component(reports)
    assert m[1] == ["برجر", "شيش"]

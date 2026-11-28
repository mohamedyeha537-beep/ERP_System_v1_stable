"""تصدير حركات الخزينة — فلترة وتصدير Excel."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from modules.pos_shifts.router_web import (
    _filter_treasury_entries,
    _treasury_export_rows,
)


def _entry(*, direction="IN", days_ago=0, source="sale", amount="10"):
    return SimpleNamespace(
        at=datetime.now() - timedelta(days=days_ago),
        direction=direction,
        amount=Decimal(amount),
        category_ar="اختبار",
        source_kind=source,
        reference="R1",
        employee_name="موظف",
        session_label="جلسة #1",
        notes="بيان",
        flow_from="أ",
        flow_to="ب",
        method_name="كاش",
    )


def test_filter_treasury_by_source_and_direction():
    rows = [
        _entry(source="sale", direction="IN"),
        _entry(source="transfer", direction="OUT"),
        _entry(source="sale", direction="OUT"),
    ]
    filtered = _filter_treasury_entries(
        rows,
        direction="in",
        day=None,
        day_from=None,
        day_to=None,
        source="sale",
    )
    assert len(filtered) == 1
    assert filtered[0].source_kind == "sale"
    assert filtered[0].direction == "IN"


def test_filter_treasury_by_date_range():
    rows = [
        _entry(days_ago=0),
        _entry(days_ago=5),
        _entry(days_ago=10),
    ]
    today = rows[0].at.date()
    filtered = _filter_treasury_entries(
        rows,
        direction="all",
        day=None,
        day_from=today - timedelta(days=6),
        day_to=today,
        source="",
    )
    assert len(filtered) == 2


def test_treasury_export_rows_split_in_out():
    rows = _treasury_export_rows(
        [
            _entry(direction="IN", amount="12.5"),
            _entry(direction="OUT", amount="3"),
        ]
    )
    assert rows[0][10] == Decimal("12.5")
    assert rows[0][11] == Decimal("0")
    assert rows[1][10] == Decimal("0")
    assert rows[1][11] == Decimal("3")

"""بحث تقرير المصروفات بكلمة."""
from decimal import Decimal
from types import SimpleNamespace

from modules.reporting.expense_search import (
    expense_rollups,
    filter_expenses,
    normalize_expense_query,
)


def _row(**kwargs):
    base = {
        "id": 1,
        "supplier": "",
        "note": "",
        "expense_category": "",
        "supplier_invoice_ref": None,
        "amount": Decimal("0"),
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_search_finds_supplier_name_only():
    rows = [
        _row(id=281, supplier="خليل رأفت خليل", note="خليل", expense_category="سلف موظفين", amount=Decimal("200")),
        _row(id=272, supplier="عبدالله", note="عبدو", expense_category="سلف موظفين", amount=Decimal("100")),
    ]
    found = filter_expenses(rows, "خليل", lambda _item: "كاش")
    assert [row.id for row in found] == [281]


def test_search_matches_note_and_wallet():
    rows = [
        _row(id=10, supplier="—", note="تم التسليم لخليل", amount=Decimal("50")),
        _row(id=11, supplier="سكر", note="تشغيل", amount=Decimal("10")),
    ]
    assert [row.id for row in filter_expenses(rows, "تسليم", lambda _item: "")] == [10]
    assert [row.id for row in filter_expenses(rows, "استقبال", lambda item: "استقبال الفندق — كاش" if item.id == 11 else "كاش")] == [11]


def test_blank_query_keeps_every_row():
    rows = [_row(id=1, supplier="خليل"), _row(id=2, supplier="عبدالله")]
    assert filter_expenses(rows, "   ", lambda _item: "") == rows


def test_rollups_follow_the_filtered_rows():
    rows = filter_expenses(
        [
            _row(id=1, supplier="خليل", expense_category="سلف موظفين", amount=Decimal("200")),
            _row(id=2, supplier="خليل", expense_category="تشغيل", amount=Decimal("10")),
            _row(id=3, supplier="عبدالله", expense_category="سلف موظفين", amount=Decimal("100")),
        ],
        "خليل",
        lambda _item: "كاش",
    )
    count, total, by_cat, by_wallet = expense_rollups(rows, lambda _item: "كاش")
    assert count == 2
    assert total == Decimal("210")
    assert by_cat[0][0] == "سلف موظفين"
    assert by_wallet == [("كاش", 2, Decimal("210"))]
    assert normalize_expense_query("  خليل   رأفت  ") == "خليل رأفت"

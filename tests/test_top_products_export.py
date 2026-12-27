"""تصدير أفضل المنتجات مبيعاً — Excel / CSV صفوف."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from modules.reporting.exports import SheetSpec, make_csv, make_xlsx
from modules.reporting.top_products_export import build_top_products_export_table


def test_build_top_products_export_table_ranks_and_totals():
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    items = [
        ("كوبتشينو", Decimal("12"), Decimal("180.000")),
        ("شاي", Decimal("8"), Decimal("40.000")),
    ]
    headers, rows, meta = build_top_products_export_table(
        items, period_label="الشهر الحالي", start=start, end=end
    )
    assert headers == ["#", "الصنف", "الكمية", "الإيراد (د.ل)"]
    assert rows[0] == [1, "كوبتشينو", Decimal("12"), Decimal("180.000")]
    assert rows[1][1] == "شاي"
    meta_map = {r[0]: r[1] for r in meta}
    assert meta_map["عدد الأصناف"] == 2
    assert meta_map["إجمالي الإيراد (د.ل)"] == Decimal("220.000")
    assert meta_map["إجمالي الكمية"] == Decimal("20")


def test_top_products_xlsx_bytes_nonempty():
    headers, rows, meta = build_top_products_export_table(
        [("منتج", Decimal("1"), Decimal("5"))],
        period_label="اليوم",
        start=datetime(2026, 12, 18, tzinfo=timezone.utc),
        end=datetime(2026, 12, 19, tzinfo=timezone.utc),
    )
    body = make_xlsx(
        [
            SheetSpec(name="ملخص الفترة", headers=["البند", "القيمة"], rows=meta),
            SheetSpec(name="أفضل المبيعات", headers=headers, rows=rows),
        ]
    )
    assert body[:2] == b"PK"
    assert len(body) > 500


def test_top_products_csv_includes_arabic_bom():
    headers, rows, _meta = build_top_products_export_table(
        [("عصير", Decimal("3"), Decimal("15"))],
        period_label="اليوم",
        start=datetime(2026, 12, 18, tzinfo=timezone.utc),
        end=datetime(2026, 12, 19, tzinfo=timezone.utc),
    )
    text = make_csv(headers, rows)
    assert text.startswith("\ufeff")
    assert "عصير" in text
    assert "15.000" in text

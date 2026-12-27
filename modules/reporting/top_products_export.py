"""تصدير تقرير أفضل المنتجات مبيعاً — صفوف مشتركة لـ CSV / Excel / PDF."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Sequence


def build_top_products_export_table(
    items: Sequence[tuple[str, Decimal, Decimal]],
    *,
    period_label: str,
    start: datetime,
    end: datetime,
) -> tuple[list[str], list[list], list[list]]:
    """يبني (عناوين الجدول، صفوف الترتيب، صفوف ميتا الفترة).

    items: (اسم الصنف، كمية صافية، إيراد صافٍ) مرتبة تنازلياً بالإيراد.
    """
    from app.datetime_local import format_local_dt

    meta_rows: list[list] = [
        ["التقرير", "أفضل المنتجات مبيعاً"],
        ["الفترة", period_label],
        [
            "من",
            format_local_dt(start, "%Y-%m-%d %H:%M"),
        ],
        [
            "إلى",
            format_local_dt(end, "%Y-%m-%d %H:%M"),
        ],
        ["عدد الأصناف", len(items)],
    ]
    if items:
        qty_sum = sum((row[1] for row in items), Decimal("0"))
        rev_sum = sum((row[2] for row in items), Decimal("0"))
        meta_rows.append(["إجمالي الكمية", qty_sum])
        meta_rows.append(["إجمالي الإيراد (د.ل)", rev_sum])

    headers = ["#", "الصنف", "الكمية", "الإيراد (د.ل)"]
    data_rows: list[list] = [
        [idx, name, qty, revenue]
        for idx, (name, qty, revenue) in enumerate(items, start=1)
    ]
    return headers, data_rows, meta_rows

"""تفاصيل طلب المطعم الأونلاين في الرسالة وملخص جلسة البيع."""
from decimal import Decimal
from types import SimpleNamespace

from modules.messaging.chat_order_service import (
    append_order_item_details,
    sale_items_detail_text,
    sale_items_summary,
)


def _line(name: str, qty: str, total: str, note: str = ""):
    return SimpleNamespace(
        product=SimpleNamespace(name_ar=name),
        product_id=1,
        quantity=Decimal(qty),
        line_total=Decimal(total),
        line_note=note or None,
    )


def test_confirmation_appends_item_details():
    sale = SimpleNamespace(
        lines=[
            _line("برجر", "2", "24.000"),
            _line("عصير", "1", "5.000", "بدون ثلج"),
        ]
    )
    rendered = append_order_item_details(
        "تم استقبال طلبك رقم 9.",
        "تم استقبال طلبك رقم {order_id}.",
        sale_items_detail_text(sale),
    )
    assert "تفاصيل الطلب:" in rendered
    assert "برجر × 2.000 = 24.000 د.ل" in rendered
    assert "عصير × 1.000 = 5.000 د.ل (بدون ثلج)" in rendered


def test_template_items_placeholder_is_not_duplicated():
    rendered = append_order_item_details(
        "الأصناف:\n• برجر",
        "الأصناف:\n{items}",
        "• برجر",
    )
    assert rendered.count("برجر") == 1


def test_pos_summary_lists_items():
    sale = SimpleNamespace(
        lines=[
            _line("برجر", "2", "24"),
            _line("عصير", "1", "5"),
        ]
    )
    assert sale_items_summary(sale) == "برجر ×2، عصير ×1"

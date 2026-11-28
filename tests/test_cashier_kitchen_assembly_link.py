"""كاشير: لا طباعة يدوية للمطبخ من الشريط؛ الإرسال فقط."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_pos_sidebar_open_order_has_no_manual_print_button():
    html = (ROOT / "app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    # زر الطباعة اليدوية أثناء الطلب المفتوح أُزيل؛ يبقى لفاتورة مكتملة فقط
    assert 'data-doc-kind="invoice"' in html
    assert "إرسال للتجهيز" in html
    assert "إرسال للتجهيز وطباعة" not in html
    assert "ورقة تجميع المطبخ" not in html
    assert "/admin/kds/print-sale/{{ sale.id }}" not in html


def test_prebill_assembly_link_uses_pos_kitchen_print():
    html = (ROOT / "app/templates/receipt_prebill.html").read_text(encoding="utf-8")
    assert "/pos/order/{{ sale.id }}/kitchen-print" in html
    assert "/admin/kds/print-sale/{{ sale.id }}" not in html

"""كاشير: لا طباعة يدوية للمطبخ من الشريط؛ الإرسال فقط."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_pos_sidebar_open_order_has_no_manual_print_button():
    html = (ROOT / "app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    # لا طباعة يدوية لأمر المطبخ من الشريط؛ فاتورة الحساب للزبون (prebill) مسموحة
    assert 'data-doc-kind="invoice"' in html
    assert 'data-doc-kind="account"' in html
    assert "pos-receipt-preview-btn" in html
    assert "طباعة فاتورة الحساب للزبون" in html
    assert "إرسال للتجهيز" in html
    assert "إرسال للتجهيز وطباعة" not in html
    assert "ورقة تجميع المطبخ" not in html
    assert "/admin/kds/print-sale/{{ sale.id }}" not in html


def test_pos_sidebar_footer_order_prebill_cancel_checkout():
    html = (ROOT / "app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    i_pre = html.find("طباعة فاتورة الحساب للزبون")
    i_cancel = html.find("إلغاء هذا الطلب")
    i_pay = html.find("إتمام البيع واختيار الدفع")
    assert i_pre != -1 and i_cancel != -1 and i_pay != -1
    assert i_pre < i_cancel < i_pay


def test_prebill_assembly_link_uses_pos_kitchen_print():
    html = (ROOT / "app/templates/receipt_prebill.html").read_text(encoding="utf-8")
    assert "/pos/order/{{ sale.id }}/kitchen-print" in html
    assert "/admin/kds/print-sale/{{ sale.id }}" not in html

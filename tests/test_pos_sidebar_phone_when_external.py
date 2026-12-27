"""طلب خارجي بدون عميل: شريط الفاتورة يعرض حقل الهاتف وليس تحذيراً معطلاً فقط."""
from __future__ import annotations

from pathlib import Path


def test_sidebar_embeds_phone_form_for_external_without_customer() -> None:
    text = Path("app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    assert "ctx == 'EXTERNAL' and not customer" in text
    assert "_pos_rail_customer.html" in text
    assert "pos-sidebar-customer-form" in text
    assert 'name="customer_phone"' in Path(
        "app/templates/_pos_rail_customer.html"
    ).read_text(encoding="utf-8")
    block_start = text.index("{% elif ctx == 'EXTERNAL' and not customer %}")
    block = text[block_start : block_start + 1200].split("{% elif can_pay %}")[0]
    assert "أدخل رقم الهاتف قبل الطباعة أو الدفع" in block
    assert "sidebar-customer-phone" in block
    assert 'type="button" disabled' not in block

"""واجهة صرف نقاط الولاء ظاهرة في شاشة التحصيل."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_checkout_body_embeds_loyalty_redeem_in_customer_section() -> None:
    html = (ROOT / "app/templates/_pos_checkout_body.html").read_text(encoding="utf-8")
    assert 'id="checkout-loyalty-redeem"' in html
    assert "قسم العملاء ونقاط الولاء" in html
    # داخل هدف HTMX للعملاء — قبل قسم الموظفين
    i_fields = html.find('id="checkout-customer-fields"')
    i_loyalty = html.find('id="checkout-loyalty-redeem"')
    i_employee = html.find("قسم الموظفين")
    assert i_fields != -1 and i_loyalty != -1 and i_employee != -1
    assert i_fields < i_loyalty < i_employee


def test_bind_customer_response_includes_loyalty_redeem_inline() -> None:
    """بعد التعرّف على الهاتف يجب أن يصل صرف النقاط في نفس swap وليس OOB فقط."""
    html = (ROOT / "app/templates/_checkout_bind_customer.html").read_text(
        encoding="utf-8"
    )
    assert 'id="checkout-loyalty-redeem"' in html
    assert "_checkout_loyalty_redeem.html" in html
    # حاوية الولاء نفسها ليست OOB
    for line in html.splitlines():
        if "checkout-loyalty-redeem" in line and "hx-swap-oob" in line:
            raise AssertionError("loyalty redeem must not rely on hx-swap-oob")


def test_loyalty_redeem_template_has_use_points_and_phone_hint() -> None:
    html = (ROOT / "app/templates/_checkout_loyalty_redeem.html").read_text(
        encoding="utf-8"
    )
    assert "استخدام نقاط الولاء" in html
    assert "use-loyalty-redeem" in html
    assert "لصرف نقاط الولاء" in html
    assert "أدخل رقم هاتف الزبون" in html


def test_checkout_phone_trigger_does_not_require_html5_valid_only() -> None:
    html = (ROOT / "app/templates/_checkout_customer_fields.html").read_text(
        encoding="utf-8"
    )
    assert "validity.valid" not in html
    assert "keyup changed delay" in html


def test_checkout_js_blocks_bind_until_phone_complete() -> None:
    js = (ROOT / "app/static/pos_checkout.js").read_text(encoding="utf-8")
    assert "/pos/checkout/bind-customer" in js
    assert "digits.length < 10" in js

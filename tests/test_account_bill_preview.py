"""فاتورة الحساب للزبون: نافذة معاينة بأسعار وإجمالي."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_account_bill_template_shows_prices_and_total() -> None:
    html = (ROOT / "app/templates/receipt_account_bill.html").read_text(encoding="utf-8")
    assert "السعر" in html
    assert "الإجمالي" in html
    assert "pos_money(line.unit_price)" in html
    assert "pos_money(sale.total)" in html
    assert "فاتورة حساب — غير مدفوعة" in html
    assert "بدون أسعار" not in html


def test_js_maps_account_kind_to_account_bill_preview() -> None:
    js = (ROOT / "app/static/pos_receipt_print.js").read_text(encoding="utf-8")
    assert 'kind === "account"' in js
    assert "/pos/account-bill/" in js


def test_prebill_template_remains_without_prices() -> None:
    html = (ROOT / "app/templates/receipt_prebill.html").read_text(encoding="utf-8")
    assert "بدون أسعار" in html
    assert "pos_money(line.unit_price)" not in html

"""شعار الطباعة منفصل عن شعار الواجهة الملوّن."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_restaurant_receipts_prefer_print_logo() -> None:
    for name in (
        "receipt_print.html",
        "receipt_account_bill.html",
        "receipt_prebill.html",
    ):
        html = (ROOT / "app/templates" / name).read_text(encoding="utf-8")
        assert "brand.print_logo_url" in html, name
        assert "brand.print_logo_url or brand.logo_url" not in html, name
        assert "receipt-logo" in html, name


def test_pos_header_keeps_interface_logo_not_print_logo() -> None:
    html = (ROOT / "app/templates/base_pos.html").read_text(encoding="utf-8")
    assert "brand.logo_url" in html
    assert "brand.print_logo_url" not in html

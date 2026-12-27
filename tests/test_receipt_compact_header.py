"""فاتورة حرارية: رأس مضغوط بعد الشعار، وأصفار عشرية أصغر لتوفير العرض."""
from __future__ import annotations

from pathlib import Path

from app.number_format import format_money_display_markup, format_money_markup

ROOT = Path(__file__).resolve().parents[1]


def test_receipt_css_compacts_header_below_logo() -> None:
    css = (ROOT / "app/static/receipt_print.css").read_text(encoding="utf-8")
    assert "receipt-header-body" in css
    assert "transform: scale(0.72)" in css
    assert "transform-origin: top center" in css


def test_receipt_css_makes_decimal_zeros_half_size_and_not_bold() -> None:
    css = (ROOT / "app/static/receipt_print.css").read_text(encoding="utf-8")
    assert ".receipt-page.paper-80mm .num-frac" in css
    assert ".receipt-capture-root .num-frac" in css
    block = css.split(".receipt-page.paper-80mm .num-frac", 1)[1][:620]
    assert "transform: scale(0.5)" in block
    assert "font-weight: 400" in block
    assert "font-weight: 700" not in block
    assert "display: inline-block" in block
    assert "direction: ltr" in css
    assert ".money-num" in css


def test_receipt_templates_mark_header_lines_for_compact_print() -> None:
    for name in (
        "receipt_print.html",
        "receipt_account_bill.html",
        "receipt_prebill.html",
    ):
        html = (ROOT / "app/templates" / name).read_text(encoding="utf-8")
        assert "receipt-header-compact" in html, name
        assert "receipt-header-body" in html, name
        assert "receipt-meta-line" in html, name
        assert "receipt_print.css?v=14" in html, name
        assert "receipt-print-lock" in html, name
        assert "scale(0.72)" in html, name
        assert "scale(0.5)" in html, name


def test_print_css_keeps_thermal_width_instead_of_expanding() -> None:
    css = (ROOT / "app/static/receipt_print.css").read_text(encoding="utf-8")
    assert "@media print" in css
    assert ".receipt-page.paper-80mm" in css
    assert "max-width: 80mm !important" in css
    assert "max-width: none !important" not in css.split("@media print", 2)[-1]


def test_money_markup_keeps_value_and_shrinks_fraction_span() -> None:
    html = str(format_money_markup("56"))
    assert "56" in html
    assert 'class="num-frac"' in html
    assert 'dir="ltr"' in html
    assert ".000" in html
    display = str(format_money_display_markup("56.000"))
    assert "56" in display
    assert 'class="num-frac"' in display
    assert 'dir="ltr"' in display
    assert ".000" in display
    assert format_money_display_markup("5.6").count("num-frac") == 1

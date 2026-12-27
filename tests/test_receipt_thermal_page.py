"""طباعة الفاتورة الحرارية يجب أن تطابق عرض الورقة بلا إزاحة لليسار."""
from __future__ import annotations

from pathlib import Path

from modules.settings.service import get_paper_css

ROOT = Path(__file__).resolve().parents[1]


def test_thermal_paper_css_uses_valid_page_size_and_zero_margin() -> None:
    paper_80 = get_paper_css("80mm")
    paper_58 = get_paper_css("58mm")
    assert paper_80["size"] == "80mm 297mm"
    assert paper_80["margin"] == "0"
    assert paper_80["max_width"] == "80mm"
    assert paper_58["size"] == "58mm 297mm"
    assert paper_58["margin"] == "0"
    assert paper_58["max_width"] == "58mm"
    assert "auto" not in paper_80["size"]
    assert "auto" not in paper_58["size"]


def test_sheet_paper_css_keeps_existing_margins() -> None:
    assert get_paper_css("A4")["margin"] == "12mm"
    assert get_paper_css("A5")["margin"] == "10mm"
    assert get_paper_css("A4")["size"] == "A4"


def test_print_css_keeps_thermal_padding_inside_page() -> None:
    css = (ROOT / "app/static/receipt_print.css").read_text(encoding="utf-8")
    print_css = css.split("@media print {", 1)[1].split("/* المقاسات", 1)[0]
    assert "margin: 0 auto" in print_css
    assert ".receipt-page.paper-80mm" in print_css
    assert "padding: 2mm 3mm" in print_css
    assert "width: 80mm !important" in print_css
    assert "max-width: 80mm !important" in print_css
    assert "max-width: none !important" not in print_css


def test_customer_receipt_templates_bust_print_css_cache() -> None:
    for name in (
        "receipt_print.html",
        "receipt_account_bill.html",
        "receipt_prebill.html",
    ):
        html = (ROOT / "app/templates" / name).read_text(encoding="utf-8")
        assert "receipt_print.css?v=14" in html, name
        assert "paper_css.margin" in html, name


def test_thermal_page_height_follows_receipt_content_not_a4() -> None:
    js = (ROOT / "app/static/receipt_thermal_page.js").read_text(encoding="utf-8")
    assert "applyThermalPageSize" in js
    assert "beforeprint" in js
    assert "receipt-capture-root" in js
    assert "297" not in js
    assert "size:" in js or 'size: "' in js or "size:" in js.replace(" ", "")
    assert "mm" in js

    for name in (
        "receipt_print.html",
        "receipt_account_bill.html",
        "receipt_prebill.html",
        "kitchen_ticket_print.html",
        "kitchen_master_print.html",
        "disbursement_voucher.html",
    ):
        html = (ROOT / "app/templates" / name).read_text(encoding="utf-8")
        assert "receipt_thermal_page.js" in html, name

    actions = (ROOT / "app/templates/_receipt_print_actions.html").read_text(
        encoding="utf-8"
    )
    assert "applyThermalPageSize" in actions
    assert actions.index("applyThermalPageSize") < actions.index("window.print()")

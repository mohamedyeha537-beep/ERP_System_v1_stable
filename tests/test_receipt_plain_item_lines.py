"""فاتورة الزبون: أصناف بلا عناوين فئات، واسم الصنف في سطر واحد."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.printing.receipt_text import build_sale_receipt_text, build_sale_whatsapp_text
from modules.sales.models import SaleContext

ROOT = Path(__file__).resolve().parents[1]


def _receipt_templates() -> list[Path]:
    return [
        ROOT / "app/templates/receipt_print.html",
        ROOT / "app/templates/receipt_account_bill.html",
        ROOT / "app/templates/receipt_prebill.html",
    ]


def test_customer_receipt_templates_omit_category_headers() -> None:
    for path in _receipt_templates():
        html = path.read_text(encoding="utf-8")
        assert "receipt-section-row" not in html, path.name
        assert "receipt-subgroup-row" not in html, path.name
        assert "sec.root_title" not in html, path.name
        assert "sg.title" not in html, path.name
        assert "line.product.name_ar" in html, path.name


def test_receipt_css_keeps_item_name_on_one_line() -> None:
    css = (ROOT / "app/static/receipt_print.css").read_text(encoding="utf-8")
    assert "receipt-item-name" in css
    assert "white-space: nowrap" in css
    assert ".receipt-page.paper-80mm .receipt-table" in css
    # أصغر من المقاس السابق 0.95rem حتى يتسع الاسم في عمود الصنف
    block = css.split(".receipt-page.paper-80mm .receipt-table", 1)[1][:180]
    assert "0.72rem" in block or "0.74rem" in block or "0.70rem" in block


def _sale_stub(sale_id: int, total: str):
    return SimpleNamespace(
        id=sale_id,
        created_at=None,
        table=None,
        context_type=SaleContext.TABLE,
        external_order_type=None,
        delivery_zone_name=None,
        delivery_fee=None,
        customer=None,
        total=Decimal(total),
        lines=[],
    )


def _section_with_categories():
    class Sec:
        root_title = "عصائر و كوكتيل"
        subgroups = [
            SimpleNamespace(
                title="عصير",
                lines=[
                    SimpleNamespace(
                        product=SimpleNamespace(name_ar="ليمون بالنعناع"),
                        quantity=Decimal("1"),
                        unit_price=Decimal("15"),
                        line_total=Decimal("15"),
                        line_note="",
                    )
                ],
            )
        ]

    return Sec()


def test_final_receipt_text_omits_category_titles(monkeypatch) -> None:
    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [_section_with_categories()],
    )
    text = build_sale_receipt_text(
        MagicMock(),
        _sale_stub(312, "15.000"),
        store_name="اختبار",
        title="فاتورة",
        is_prebill=False,
    )
    assert "ليمون بالنعناع" in text
    assert "عصائر و كوكتيل" not in text
    assert "عصير" not in text


def test_whatsapp_receipt_text_omits_category_titles(monkeypatch) -> None:
    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [_section_with_categories()],
    )
    monkeypatch.setattr(
        "modules.customers.service.build_receipt_loyalty_context",
        lambda db, sale: {
            "loyalty_points_display": "0",
            "loyalty_show_earned": False,
        },
    )
    monkeypatch.setattr(
        "modules.payments.service.sum_sale_payments",
        lambda db, sale_id: Decimal("15"),
    )
    monkeypatch.setattr(
        "modules.refunds.service.sale_outstanding_total",
        lambda db, sale: Decimal("0"),
    )
    text = build_sale_whatsapp_text(
        MagicMock(),
        _sale_stub(312, "15.000"),
        store_name="اختبار",
    )
    assert "ليمون بالنعناع" in text
    assert "عصائر و كوكتيل" not in text
    assert "*عصير*" not in text

"""تجميع حجم مبيعات الأصناف من صفوف تقرير فواتير الصنف."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from modules.reporting.queries import ProductInvoiceRow, product_volume_breakdown


def _row(
    *,
    sale_id: int,
    product_id: int,
    name: str,
    qty: str,
    line_total: str,
) -> ProductInvoiceRow:
    return ProductInvoiceRow(
        sale_id=sale_id,
        sale_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        product_id=product_id,
        product_name=name,
        quantity=Decimal(qty),
        unit_price=Decimal("10"),
        line_total=Decimal(line_total),
        sale_total=Decimal(line_total),
        source="POS",
        context_type="TABLE",
        customer_name=None,
    )


def test_product_volume_breakdown_aggregates_qty_amount_and_invoices():
    rows = [
        _row(sale_id=1, product_id=10, name="سلطة فتوش", qty="2", line_total="50"),
        _row(sale_id=2, product_id=10, name="سلطة فتوش", qty="1", line_total="25"),
        _row(sale_id=2, product_id=11, name="سلطة سيزر", qty="3", line_total="90"),
    ]
    out = product_volume_breakdown(rows)
    assert len(out) == 2
    assert out[0].product_name == "سلطة سيزر"
    assert out[0].qty_total == Decimal("3.0000")
    assert out[0].amount_total == Decimal("90.000")
    assert out[0].invoice_count == 1
    assert out[1].product_name == "سلطة فتوش"
    assert out[1].qty_total == Decimal("3.0000")
    assert out[1].amount_total == Decimal("75.000")
    assert out[1].invoice_count == 2


def test_product_volume_breakdown_empty():
    assert product_volume_breakdown([]) == []

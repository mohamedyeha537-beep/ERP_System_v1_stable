"""خصم مالي ثابت على فاتورة مكتملة — توزيع نسبي على أسعار البنود."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from modules.sales.invoice_edit import (
    InvoiceEditError,
    build_money_discount_line_updates,
)


def _line(lid: int, qty: str, price: str) -> SimpleNamespace:
    q = Decimal(qty)
    p = Decimal(price)
    return SimpleNamespace(
        id=lid,
        quantity=q,
        unit_price=p,
        line_total=(q * p).quantize(Decimal("0.001")),
    )


def test_build_discount_100_minus_17():
    lines = [_line(1, "1", "40.000"), _line(2, "2", "30.000")]  # 40 + 60 = 100
    updates = build_money_discount_line_updates(lines, discount_amount=Decimal("17"))
    new_total = sum(
        (updates[i][0] * updates[i][1] for i in updates), Decimal("0")
    ).quantize(Decimal("0.001"))
    assert new_total == Decimal("83.000")


def test_discount_rejects_zero_or_full():
    lines = [_line(1, "1", "100.000")]
    with pytest.raises(InvoiceEditError):
        build_money_discount_line_updates(lines, discount_amount=Decimal("0"))
    with pytest.raises(InvoiceEditError):
        build_money_discount_line_updates(lines, discount_amount=Decimal("100"))


def test_discount_single_line():
    lines = [_line(9, "1", "50.000")]
    updates = build_money_discount_line_updates(lines, discount_amount=Decimal("5"))
    assert updates[9][0] == Decimal("1.0000")
    assert (updates[9][0] * updates[9][1]).quantize(Decimal("0.001")) == Decimal(
        "45.000"
    )


def test_open_sale_discount_function_exported():
    from modules.sales.invoice_edit import apply_open_sale_money_discount

    assert callable(apply_open_sale_money_discount)

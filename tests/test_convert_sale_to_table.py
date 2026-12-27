"""تحويل فاتورة مكتملة من توصيل إلى طلب طاولة."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from modules.sales.invoice_edit import (
    InvoiceEditError,
    _apply_settlement_correction,
    _clear_sale_delivery_fields,
)
from modules.sales.models import ExternalOrderType, SaleContext


def _sale(**kwargs):
    base = dict(
        id=9893,
        total=Decimal("56.000"),
        context_type=SaleContext.EXTERNAL,
        table_id=35,
        booking_id=None,
        external_order_type=ExternalOrderType.DELIVERY,
        delivery_zone_id=23,
        delivery_zone_name="الحدايق",
        delivery_fee=Decimal("10.000"),
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_clear_sale_delivery_fields():
    sale = _sale()
    _clear_sale_delivery_fields(sale)
    assert sale.external_order_type == ExternalOrderType.PICKUP
    assert sale.delivery_zone_id is None
    assert sale.delivery_zone_name is None
    assert sale.delivery_fee == Decimal("0")


def test_apply_settlement_table_keeps_payment_and_clears_delivery(monkeypatch):
    sale = _sale()
    pay = SimpleNamespace(payment_method_id=16, amount=Decimal("56.000"))
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id=35, is_active=True, name_ar="15")
    dcs = SimpleNamespace(id=27, sale_id=9893, amount=Decimal("10"))
    handoff = SimpleNamespace(id=9, sale_id=9893, driver_name="جعفر", driver_phone="0913546786")
    # room_charge, delivery cash, delivery handoff
    db.scalar.side_effect = [None, dcs, handoff]

    monkeypatch.setattr(
        "modules.sales.invoice_edit.list_sale_payments",
        lambda _db, _sid: [pay],
    )

    deleted: list = []
    db.delete.side_effect = deleted.append

    _apply_settlement_correction(
        db,
        sale=sale,
        settlement_type="table",
        payment_method_id=None,
        room_id=None,
        guest_name=None,
        note=None,
        reason="أُغلق توصيلاً بالخطأ",
        user_id=1,
        returned_total=Decimal("0"),
        table_id=35,
    )

    assert sale.context_type == SaleContext.TABLE
    assert sale.table_id == 35
    assert sale.delivery_fee == Decimal("0")
    assert sale.delivery_zone_id is None
    assert pay.amount == Decimal("56.000")
    assert deleted == [dcs, handoff]


def test_apply_settlement_table_requires_reason():
    sale = _sale()
    db = MagicMock()
    with pytest.raises(InvoiceEditError, match="سبب"):
        _apply_settlement_correction(
            db,
            sale=sale,
            settlement_type="table",
            payment_method_id=None,
            room_id=None,
            guest_name=None,
            note=None,
            reason="",
            user_id=1,
            returned_total=Decimal("0"),
            table_id=35,
        )


def test_apply_settlement_table_requires_table_when_missing(monkeypatch):
    sale = _sale(table_id=None)
    pay = SimpleNamespace(payment_method_id=16, amount=Decimal("56.000"))
    db = MagicMock()
    db.scalar.return_value = None
    monkeypatch.setattr(
        "modules.sales.invoice_edit.list_sale_payments",
        lambda _db, _sid: [pay],
    )
    with pytest.raises(InvoiceEditError, match="الطاولة"):
        _apply_settlement_correction(
            db,
            sale=sale,
            settlement_type="table",
            payment_method_id=None,
            room_id=None,
            guest_name=None,
            note=None,
            reason="خطأ توصيل",
            user_id=1,
            returned_total=Decimal("0"),
            table_id=None,
        )

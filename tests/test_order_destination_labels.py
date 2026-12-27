"""وجهة الطلب على تذاكر المطبخ وشاشة KDS والفاتورة النهائية."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.printing.receipt_text import build_sale_receipt_text, build_sale_whatsapp_text
from modules.printing.service import build_kitchen_ticket_text
from modules.sales.models import ExternalOrderType, SaleContext
from modules.sales.order_destination import order_destination_label

ROOT = Path(__file__).resolve().parents[1]


def _line():
    return SimpleNamespace(
        id=1,
        product=SimpleNamespace(name_ar="ستيك"),
        quantity=Decimal("1"),
        line_note="",
        unit_price=Decimal("10"),
        line_total=Decimal("10"),
    )


def _sale(**kwargs):
    base = dict(
        id=88,
        created_at=None,
        table=None,
        table_id=None,
        context_type=SaleContext.TABLE,
        external_order_type=ExternalOrderType.PICKUP,
        delivery_zone_name=None,
        delivery_fee=None,
        customer=None,
        total=Decimal("10.000"),
        lines=[],
        booking_id=None,
        room_id=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_destination_label_table_delivery_pickup_and_room():
    table = order_destination_label(
        _sale(table=SimpleNamespace(name_ar="5"), table_id=5),
        audience="kitchen",
    )
    delivery = order_destination_label(
        _sale(
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
            delivery_zone_name="الحدائق",
        ),
        audience="kitchen",
    )
    pickup = order_destination_label(
        _sale(context_type=SaleContext.EXTERNAL, external_order_type=ExternalOrderType.PICKUP),
        audience="kitchen",
    )
    room = order_destination_label(
        _sale(context_type=SaleContext.ROOM),
        room_number="12",
        audience="kitchen",
    )
    assert "طاولة" in table and "5" in table
    assert "توصيل" in delivery
    assert "خارجي" in pickup
    assert "شقة" in room and "12" in room
    leftover = order_destination_label(
        _sale(
            table=SimpleNamespace(name_ar="9"),
            table_id=9,
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
        ),
        audience="kitchen",
    )
    assert "توصيل" in leftover
    assert "طاولة" not in leftover


def test_invoice_destination_uses_customer_wording():
    assert "الطلب لطاولة" in order_destination_label(
        _sale(table=SimpleNamespace(name_ar="A3"), table_id=3),
        audience="invoice",
    )
    assert "توصيل" in order_destination_label(
        _sale(
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
        ),
        audience="invoice",
    )
    assert "شقة رقم 21" in order_destination_label(
        _sale(context_type=SaleContext.ROOM),
        room_number="21",
        audience="invoice",
    )
    assert "خارجي" in order_destination_label(
        _sale(context_type=SaleContext.EXTERNAL),
        audience="invoice",
    )


def test_kitchen_ticket_text_shows_table_delivery_pickup_and_room():
    lines = [_line()]
    table_text = build_kitchen_ticket_text(
        _sale(table=SimpleNamespace(name_ar="7"), table_id=7),
        "مشويات",
        lines,
    )
    delivery_text = build_kitchen_ticket_text(
        _sale(
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
            delivery_zone_name="وسط المدينة",
        ),
        "مشويات",
        lines,
    )
    pickup_text = build_kitchen_ticket_text(
        _sale(context_type=SaleContext.EXTERNAL),
        "مشويات",
        lines,
    )
    room_text = build_kitchen_ticket_text(
        _sale(context_type=SaleContext.ROOM),
        "مشويات",
        lines,
        destination_label="تجهيز للشقة رقم 15",
    )
    assert "طاولة" in table_text and "7" in table_text
    assert "توصيل" in delivery_text
    assert "خارجي" in pickup_text
    assert "شقة" in room_text and "15" in room_text
    assert "10" not in table_text


def test_receipt_text_shows_table_delivery_pickup_and_room(monkeypatch):
    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [],
    )
    table = build_sale_receipt_text(
        MagicMock(),
        _sale(table=SimpleNamespace(name_ar="9"), table_id=9),
        store_name="روف",
        title="فاتورة",
        is_prebill=False,
    )
    delivery = build_sale_receipt_text(
        MagicMock(),
        _sale(
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
            delivery_zone_name="البحر",
        ),
        store_name="روف",
        title="فاتورة",
        is_prebill=False,
    )
    pickup = build_sale_receipt_text(
        MagicMock(),
        _sale(context_type=SaleContext.EXTERNAL),
        store_name="روف",
        title="فاتورة",
        is_prebill=False,
    )
    room = build_sale_receipt_text(
        MagicMock(),
        _sale(context_type=SaleContext.ROOM),
        store_name="روف",
        title="فاتورة",
        is_prebill=False,
        room_hint="18",
    )
    assert "طاولة" in table and "9" in table
    assert "توصيل" in delivery
    assert "خارجي" in pickup
    assert "شقة" in room and "18" in room


def test_whatsapp_receipt_includes_destination(monkeypatch):
    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [],
    )
    monkeypatch.setattr(
        "modules.customers.service.build_receipt_loyalty_context",
        lambda db, sale: {"loyalty_points_display": "0", "loyalty_show_earned": False},
    )
    monkeypatch.setattr(
        "modules.payments.service.sum_sale_payments",
        lambda db, sale_id: Decimal("10"),
    )
    monkeypatch.setattr(
        "modules.refunds.service.sale_outstanding_total",
        lambda db, sale: Decimal("0"),
    )
    text = build_sale_whatsapp_text(
        MagicMock(),
        _sale(
            context_type=SaleContext.EXTERNAL,
            external_order_type=ExternalOrderType.DELIVERY,
            delivery_zone_name="الحدائق",
        ),
        store_name="روف",
    )
    assert "توصيل" in text


def test_print_and_kds_templates_render_destination_banner():
    kitchen = (ROOT / "app/templates/kitchen_ticket_print.html").read_text(encoding="utf-8")
    master = (ROOT / "app/templates/kitchen_master_print.html").read_text(encoding="utf-8")
    kds = (ROOT / "app/templates/admin_kds.html").read_text(encoding="utf-8")
    receipt = (ROOT / "app/templates/receipt_print.html").read_text(encoding="utf-8")
    prebill = (ROOT / "app/templates/receipt_prebill.html").read_text(encoding="utf-8")
    assert "order_destination" in kitchen
    assert "order_destination" in master
    assert "destination_label" in kds
    assert "order_destination" in receipt
    assert "order_destination" in prebill
    assert "طلب خارجي" in receipt or "خارجي" in receipt

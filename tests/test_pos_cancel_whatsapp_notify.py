"""إشعار إلغاء طلب: النظام افتراضياً، واتساب اختياري."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.sales.cancel_whatsapp_notify import (
    CANCEL_NOTIFY_PHONE_SETTING,
    build_pos_cancel_system_note,
    build_pos_cancel_whatsapp_body,
    notify_pos_order_cancelled,
    resolve_cancel_notify_channel,
    resolve_cancel_notify_phone,
)


def test_default_cancel_notify_phone_is_requested_number() -> None:
    db = MagicMock()
    with patch(
        "modules.sales.cancel_whatsapp_notify.get_setting",
        return_value="",
    ):
        assert resolve_cancel_notify_phone(db) == "0917122552"


def test_default_channel_is_system() -> None:
    db = MagicMock()
    with patch(
        "modules.sales.cancel_whatsapp_notify.get_setting",
        return_value="system",
    ):
        assert resolve_cancel_notify_channel(db) == "system"


def test_cancel_body_includes_time_and_lines() -> None:
    product = SimpleNamespace(name_ar="ستيك")
    line = SimpleNamespace(
        product=product,
        product_id=1,
        quantity=Decimal("2"),
        line_total=Decimal("180.000"),
        line_note="",
        unit_price=Decimal("90.000"),
    )
    table = SimpleNamespace(name_ar="20")
    sale = SimpleNamespace(
        id=9214,
        total=Decimal("180.000"),
        lines=[line],
        table=table,
        table_id=1,
        context_type=SimpleNamespace(value="TABLE"),
        external_order_type=None,
        customer=None,
    )
    body = build_pos_cancel_whatsapp_body(
        sale,
        cancelled_at_label="2026-12-09 03:55:10",
        reason="إلغاء مسودة",
        cashier_label="admin",
    )
    assert "إلغاء طلب" in body
    assert "#9214" in body
    assert "2026-12-09 03:55:10" in body
    assert "ستيك" in body

    note = build_pos_cancel_system_note(
        sale,
        cancelled_at_label="2026-12-09 03:55:10",
        reason="إلغاء مسودة",
        cashier_label="admin",
    )
    assert "#9214" in note
    assert "ستيك" in note
    assert "الأصناف:" in note
    assert len(note) <= 255


def test_notify_skips_when_no_lines() -> None:
    db = MagicMock()
    sale = SimpleNamespace(id=1, lines=[], total=0)
    with patch(
        "modules.sales.cancel_whatsapp_notify._load_sale_with_lines",
        return_value=sale,
    ), patch(
        "modules.dashboard_notify.service.record_activity",
    ) as rec, patch(
        "modules.messaging.outbox.enqueue_message",
    ) as enq:
        notify_pos_order_cancelled(db, sale, reason="x")
        rec.assert_not_called()
        enq.assert_not_called()


def test_notify_system_channel_records_activity_not_whatsapp() -> None:
    db = MagicMock()
    product = SimpleNamespace(name_ar="كباب")
    line = SimpleNamespace(
        product=product,
        product_id=2,
        quantity=Decimal("1"),
        line_total=Decimal("50"),
        line_note="",
        unit_price=Decimal("50"),
    )
    sale = SimpleNamespace(
        id=7,
        total=Decimal("50"),
        lines=[line],
        table=None,
        table_id=None,
        context_type=SimpleNamespace(value="EXTERNAL"),
        external_order_type=SimpleNamespace(value="PICKUP"),
        customer=None,
    )
    with patch(
        "modules.sales.cancel_whatsapp_notify._load_sale_with_lines",
        return_value=sale,
    ), patch(
        "modules.sales.cancel_whatsapp_notify.resolve_cancel_notify_channel",
        return_value="system",
    ), patch(
        "modules.dashboard_notify.service.record_activity",
    ) as rec, patch(
        "modules.dashboard_notify.activity_hub.invalidate_bell_cache",
    ), patch(
        "modules.messaging.outbox.enqueue_message",
    ) as enq:
        notify_pos_order_cancelled(db, sale, reason="إلغاء مسودة", cashier_label="c1")
        rec.assert_called_once()
        assert rec.call_args.kwargs.get("event_type") == "order_cancelled"
        assert rec.call_args.kwargs.get("ref_id") == 7
        enq.assert_not_called()


def test_notify_whatsapp_channel_sends_outbox() -> None:
    db = MagicMock()
    product = SimpleNamespace(name_ar="كباب")
    line = SimpleNamespace(
        product=product,
        product_id=2,
        quantity=Decimal("1"),
        line_total=Decimal("50"),
        line_note="",
        unit_price=Decimal("50"),
    )
    sale = SimpleNamespace(
        id=7,
        total=Decimal("50"),
        lines=[line],
        table=None,
        table_id=None,
        context_type=SimpleNamespace(value="EXTERNAL"),
        external_order_type=SimpleNamespace(value="PICKUP"),
        customer=None,
    )
    row = SimpleNamespace(id=99, status="pending")
    with patch(
        "modules.sales.cancel_whatsapp_notify._load_sale_with_lines",
        return_value=sale,
    ), patch(
        "modules.sales.cancel_whatsapp_notify.resolve_cancel_notify_channel",
        return_value="whatsapp",
    ), patch(
        "modules.sales.cancel_whatsapp_notify.get_bool",
        return_value=True,
    ), patch(
        "modules.sales.cancel_whatsapp_notify.get_setting",
        side_effect=lambda _db, key, default="": (
            "0917122552"
            if key == CANCEL_NOTIFY_PHONE_SETTING
            else ("218" if key == "messaging_country_code" else default)
        ),
    ), patch(
        "modules.dashboard_notify.service.record_activity",
    ) as rec, patch(
        "modules.messaging.outbox.enqueue_message",
        return_value=row,
    ) as enq, patch(
        "modules.messaging.outbox.send_outbox_item_now",
        return_value=row,
    ):
        notify_pos_order_cancelled(db, sale, reason="إلغاء مسودة")
        rec.assert_not_called()
        enq.assert_called_once()
        assert enq.call_args.kwargs["event_type"] == "pos.order_cancelled"

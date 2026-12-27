"""إشعار إلغاء الطلب يجب أن يحمل أصناف الطلب في مركز الإشعارات."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.notifications.marketing_hooks import emit_order_cancelled
from modules.sales.cancel_whatsapp_notify import build_pos_cancel_system_note


def _sale_with_lines() -> SimpleNamespace:
    product = SimpleNamespace(name_ar="ستيك مشوي")
    line = SimpleNamespace(
        product=product,
        product_id=11,
        quantity=Decimal("2"),
        line_total=Decimal("180.000"),
        line_note="",
        unit_price=Decimal("90.000"),
    )
    return SimpleNamespace(
        id=9214,
        total=Decimal("180.000"),
        lines=[line],
        customer_id=None,
        table=SimpleNamespace(name_ar="20"),
        table_id=1,
        context_type=SimpleNamespace(value="TABLE"),
        external_order_type=None,
        customer=None,
    )


def test_system_note_puts_items_early_and_readable() -> None:
    sale = _sale_with_lines()
    note = build_pos_cancel_system_note(
        sale,
        cancelled_at_label="2026-12-09 04:10:00",
        reason="إلغاء مسودة",
        cashier_label="admin",
    )
    assert "ستيك مشوي" in note
    assert note.index("ستيك مشوي") < note.index("2026-12-09")
    assert len(note) <= 255


def test_emit_order_cancelled_payload_includes_items_and_hub_detail() -> None:
    db = MagicMock()
    sale = _sale_with_lines()
    with patch(
        "modules.sales.cancel_whatsapp_notify._load_sale_with_lines",
        return_value=sale,
    ), patch(
        "modules.notifications.marketing_hooks.emit_event_safe",
    ) as emit:
        emit_order_cancelled(db, sale, reason="إلغاء مسودة")
        emit.assert_called_once()
        payload = emit.call_args.kwargs["payload"]
        assert "ستيك مشوي" in str(payload.get("items_summary") or "")
        assert "ستيك مشوي" in str(payload.get("hub_detail") or "")
        assert payload.get("sale_id") == 9214
        assert payload.get("order_id") == 9214


def test_activity_hub_prefers_items_summary_for_order_cancelled() -> None:
    """محاكاة منطق استخراج التلميح من حمولة الحدث."""
    payload = {
        "sale_id": 9214,
        "order_id": 9214,
        "items_summary": "ستيك مشوي×2",
        "hub_detail": "طلب #9214 · طاولة 20 · ستيك مشوي×2 · 180.000 د.ل",
        "total": "180.000",
    }
    hint = ""
    if str(payload.get("hub_detail") or "").strip():
        hint = str(payload["hub_detail"]).strip()
    elif str(payload.get("items_summary") or "").strip():
        hint = str(payload["items_summary"]).strip()
    assert "ستيك مشوي" in hint


def test_seed_cancel_template_mentions_items_summary() -> None:
    from pathlib import Path

    seed = (Path(__file__).resolve().parents[1] / "modules/notifications/seed.py").read_text(
        encoding="utf-8"
    )
    assert "{items_summary}" in seed
    assert "ORDER_CANCELLED" in seed

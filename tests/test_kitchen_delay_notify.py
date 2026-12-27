"""تنبيه تأخر تجهيز المطبخ: زمن التحضير، التكرار، ومتغيرات القالب."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.kds.delay_notify import (
    _should_notify_again,
    kitchen_delay_repeat_minutes,
    late_lines_for_age,
    product_prep_minutes,
    scan_delayed_kitchen_tickets,
)
from modules.notifications.service import NotificationService


def test_product_prep_minutes_bounds():
    assert product_prep_minutes(None) is None
    assert product_prep_minutes(SimpleNamespace(prep_minutes=None)) is None
    assert product_prep_minutes(SimpleNamespace(prep_minutes=0)) is None
    assert product_prep_minutes(SimpleNamespace(prep_minutes=15)) == 15
    assert product_prep_minutes(SimpleNamespace(prep_minutes=999)) == 240


def test_late_lines_for_age_marks_overdue_items_only():
    product_fast = SimpleNamespace(prep_minutes=5)
    product_slow = SimpleNamespace(prep_minutes=20)
    lines = [
        ("شاورما", Decimal("2"), product_fast),
        ("ستيك", Decimal("1"), product_slow),
        ("مشروب", Decimal("1"), SimpleNamespace(prep_minutes=None)),
    ]
    late = late_lines_for_age(lines, age_minutes=10)
    assert len(late) == 1
    assert late[0].name_ar == "شاورما"
    assert late[0].prep_minutes == 5
    assert late[0].overdue_minutes == 5


def test_should_notify_again_respects_repeat_window():
    now = datetime.now(timezone.utc)
    assert _should_notify_again(None, repeat_minutes=10) is True
    assert (
        _should_notify_again(now - timedelta(minutes=11), repeat_minutes=10) is True
    )
    assert (
        _should_notify_again(now - timedelta(minutes=3), repeat_minutes=10) is False
    )


def test_kitchen_delay_repeat_minutes_clamped(monkeypatch):
    db = MagicMock()

    def _get(_db, key, default=""):
        if key == "kitchen_delay_repeat_minutes":
            return "999"
        return default

    monkeypatch.setattr(
        "modules.kds.delay_notify.get_setting",
        _get,
    )
    assert kitchen_delay_repeat_minutes(db) == 240


def test_scan_skips_when_alerts_disabled(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(
        "modules.kds.delay_notify.kitchen_delay_alerts_enabled",
        lambda _db: False,
    )
    assert scan_delayed_kitchen_tickets(db) == 0


def test_scan_skips_when_no_phone(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(
        "modules.kds.delay_notify.kitchen_delay_alerts_enabled",
        lambda _db: True,
    )
    monkeypatch.setattr(
        "modules.notifications.routing.resolve_system_phones",
        lambda *a, **k: [],
    )
    assert scan_delayed_kitchen_tickets(db) == 0


def test_emit_kitchen_order_delayed_payload(monkeypatch):
    from modules.kds.delay_notify import emit_kitchen_order_delayed

    db = MagicMock()
    monkeypatch.setattr(
        "modules.kds.delay_notify.kitchen_delay_notify_phone",
        lambda _db: "0912345678",
    )
    captured: dict = {}

    def _emit(db_arg, **kwargs):
        captured.update(kwargs)
        return 42

    with patch(
        "modules.notifications.service.NotificationService.emit_event",
        side_effect=_emit,
    ):
        ok = emit_kitchen_order_delayed(
            db,
            ticket_id=9,
            sale_id=77,
            section_name="مشويات",
            age_minutes=18,
            due_minutes=10,
            late_items="• برجر × 1 — حد 10 د",
            table_label="طاولة 3",
        )

    assert ok is True
    assert captured["event_key"] == "kitchen.order_delayed"
    assert captured["source_type"] == "kitchen_ticket"
    assert captured["source_id"] == 9
    payload = captured["payload"]
    assert payload["order_id"] == 77
    assert payload["phone"] == "0912345678"
    assert payload["due_minutes"] == "10"
    assert payload["notify_slot"]
    assert "برجر" in payload["late_items"]


def test_emit_kitchen_order_delayed_false_when_disabled(monkeypatch):
    from modules.kds.delay_notify import emit_kitchen_order_delayed

    db = MagicMock()
    monkeypatch.setattr(
        "modules.kds.delay_notify.kitchen_delay_notify_phone",
        lambda _db: "0912345678",
    )
    with patch(
        "modules.notifications.service.NotificationService.emit_event",
        return_value=None,
    ):
        assert (
            emit_kitchen_order_delayed(
                db,
                ticket_id=1,
                sale_id=2,
                section_name="x",
                age_minutes=20,
                due_minutes=5,
                late_items="• x",
            )
            is False
        )


def test_template_vars_include_kitchen_delay_fields():
    db = MagicMock()
    vars_out = NotificationService._template_vars(
        db,
        {
            "age_minutes": "18",
            "due_minutes": "12",
            "late_items": "• برجر × 1",
            "table_label": "طاولة 2",
            "order_id": 55,
        },
        event_key="kitchen.order_delayed",
    )
    assert vars_out["age_minutes"] == "18"
    assert vars_out["due_minutes"] == "12"
    assert vars_out["late_items"] == "• برجر × 1"
    assert vars_out["table_label"] == "طاولة 2"

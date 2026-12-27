"""رسالة نقاط الولاء تُرسل فوراً بعد الدفع ولا تنتظر دورة الطابور."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.messaging.models import MessageOutboxStatus
from modules.notifications.models import NotificationLogStatus
from modules.notifications.service import NotificationService


def _send(event_key: str):
    db = MagicMock()
    log = SimpleNamespace(
        id=11,
        event_key=event_key,
        outbox_id=None,
        attempts=0,
        last_attempt_at=None,
        status=NotificationLogStatus.QUEUED.value,
        sent_at=None,
        error_message=None,
    )
    tpl = SimpleNamespace(image_url="", document_url="")
    recipient = SimpleNamespace(phone="0912345678", customer_id=5, telegram_chat_id=None)
    outbox = SimpleNamespace(id=77, status=MessageOutboxStatus.SENT.value, error_message=None)
    with (
        patch(
            "modules.notifications.service.enqueue_message",
            return_value=outbox,
        ) as enqueue,
        patch(
            "modules.messaging.outbox.send_outbox_item_now",
            return_value=outbox,
        ) as send_now,
    ):
        ok = NotificationService._send_log(
            db, log, tpl, "نقاطك", [], recipient, {}
        )
    return ok, log, enqueue, send_now


def test_loyalty_points_earned_is_sent_immediately():
    ok, log, enqueue, send_now = _send("loyalty.points_earned")
    assert ok is True
    enqueue.assert_called_once()
    send_now.assert_called_once()
    assert log.status == NotificationLogStatus.SENT.value
    assert log.outbox_id == 77


def test_loyalty_points_redeemed_is_sent_immediately():
    ok, log, _enqueue, send_now = _send("loyalty.points_redeemed")
    assert ok is True
    send_now.assert_called_once()
    assert log.status == NotificationLogStatus.SENT.value


def test_kitchen_ticket_stays_queued_for_worker():
    ok, log, enqueue, send_now = _send("kitchen.ticket_created")
    assert ok is True
    enqueue.assert_called_once()
    send_now.assert_not_called()
    assert log.status == NotificationLogStatus.QUEUED.value


def test_loyalty_outbox_priority_beats_kitchen_tickets():
    from modules.messaging.outbox import _OUTBOX_PRIORITY

    compiled = str(
        _OUTBOX_PRIORITY.compile(compile_kwargs={"literal_binds": True})
    )
    assert "loyalty.points_earned" in compiled
    assert "loyalty.points_redeemed" in compiled
    loyalty_pos = compiled.find("loyalty.points_earned")
    kitchen_else = compiled.rfind("ELSE")
    assert loyalty_pos != -1
    assert kitchen_else == -1 or loyalty_pos < kitchen_else

"""المفتاح العام يمنع أي HTTP إلى TextMeBot."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///./tests/test_wa_guard_{uuid.uuid4().hex[:8]}.db"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.messaging.models import MessageOutbox, MessageOutboxStatus  # noqa: E402
from modules.messaging.outbox import (  # noqa: E402
    _DispatchJob,
    _execute_dispatch_job,
    retry_outbox_item,
    send_outbox_item_now,
)
from modules.messaging.providers.textmebot import send_textmebot  # noqa: E402
from modules.messaging.providers.textmebot_gateway import (  # noqa: E402
    WhatsAppOutboundSuppressed,
    send_textmebot_guarded,
)
from modules.notifications.providers.base import OutboundMessage  # noqa: E402
from modules.notifications.providers.whatsapp import WhatsAppProvider  # noqa: E402
from modules.receipt_whatsapp.service import ReceiptWhatsAppError, dispatch_whatsapp  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PHONE = "0912345678"
BODY = "SECRET_BODY_XYZ"


class _Resp:
    status = 200

    def read(self):
        return b'{"status":"success","comment":"ok"}'

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _db():
    reset_engine()
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    reset_engine()


def _http_counter(monkeypatch):
    calls = {"n": 0}

    def _open(*_a, **_k):
        calls["n"] += 1
        return _Resp()

    monkeypatch.setattr("modules.common.safe_http.open_safe_http", _open)
    monkeypatch.setattr(
        "modules.common.safe_http_url.assert_safe_http_url", lambda *a, **k: None
    )
    monkeypatch.setattr("modules.messaging.outbox.wait_send_gap", lambda *a, **k: None)
    monkeypatch.setattr("modules.messaging.send_gap.wait_send_gap", lambda *a, **k: None)
    return calls


def _arm(db, *, enabled: bool) -> None:
    set_setting(db, "messaging_enabled", "1" if enabled else "0")
    set_setting(db, "messaging_whatsapp_provider", "textmebot")
    set_setting(db, "messaging_textmebot_apikey", "test-key")
    set_setting(db, "messaging_textmebot_apikey_hotel", "test-key-hotel")
    set_setting(
        db,
        "messaging_textmebot_base_url",
        "http://api.textmebot.com/send.php",
    )
    db.flush()


def _pending(db, event_type: str) -> MessageOutbox:
    row = MessageOutbox(
        channel="whatsapp",
        body=BODY,
        phone=PHONE,
        status=MessageOutboxStatus.PENDING.value,
        event_type=event_type,
    )
    db.add(row)
    db.flush()
    return row


def _assert_no_secrets(caplog) -> None:
    text = caplog.text
    assert "WHATSAPP_OUTBOUND_SUPPRESSED" in text
    assert "reason=global_disabled" in text
    assert PHONE not in text
    assert BODY not in text
    assert "test-key" not in text


def test_application_code_does_not_import_transport():
    allowed_suffixes = (
        "modules/messaging/providers/textmebot.py",
        "modules/messaging/providers/textmebot_gateway.py",
        "modules\\messaging\\providers\\textmebot.py",
        "modules\\messaging\\providers\\textmebot_gateway.py",
    )
    offenders = []
    for path in (ROOT / "modules").rglob("*.py"):
        rel = str(path)
        if rel.endswith(allowed_suffixes):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if "providers.textmebot import" not in line:
                continue
            if "textmebot_gateway" in line:
                continue
            if "send_textmebot" in line:
                offenders.append(rel)
    assert offenders == []


def test_direct_transport_never_http_without_permit(monkeypatch):
    calls = _http_counter(monkeypatch)
    try:
        send_textmebot(
            base_url="http://api.textmebot.com/send.php",
            apikey="test-key",
            recipient="+218912345678",
            text=BODY,
        )
    except RuntimeError as exc:
        assert "global_disabled" in str(exc)
    assert calls["n"] == 0


def test_gateway_blocked_and_log(monkeypatch, caplog):
    calls = _http_counter(monkeypatch)
    import logging

    caplog.set_level(logging.INFO)
    for db in _db():
        _arm(db, enabled=False)
        result = send_textmebot_guarded(
            db,
            source="gateway.direct",
            base_url="http://api.textmebot.com/send.php",
            apikey="test-key",
            recipient="+218912345678",
            text=BODY,
        )
        assert result.suppressed is True
        assert result.ok is False
        assert calls["n"] == 0
        _assert_no_secrets(caplog)


def test_gateway_fail_closed_on_read_error(monkeypatch):
    calls = _http_counter(monkeypatch)

    def _boom(_db):
        raise RuntimeError("settings down")

    monkeypatch.setattr("modules.messaging.service.messaging_enabled", _boom)
    for db in _db():
        _arm(db, enabled=True)
        result = send_textmebot_guarded(
            db,
            source="gateway.read_error",
            base_url="http://api.textmebot.com/send.php",
            apikey="test-key",
            recipient="+218912345678",
            text=BODY,
        )
        assert result.suppressed is True
        assert calls["n"] == 0


def test_notification_outbox_receipt_booking_campaign_retry_blocked(monkeypatch, caplog):
    calls = _http_counter(monkeypatch)
    import logging

    caplog.set_level(logging.INFO)
    for db in _db():
        _arm(db, enabled=False)
        provider = WhatsAppProvider(db)
        sent = provider.send(OutboundMessage(phone=PHONE, text=BODY))
        assert sent.ok is False
        assert calls["n"] == 0

        for event in (
            "outbox.dispatch",
            "pos.receipt_whatsapp",
            "hotel.booking_confirmed",
            "campaign.manual",
            "campaign.broadcast",
            "messaging.test",
        ):
            row = _pending(db, event)
            row = send_outbox_item_now(db, row)
            assert row.status == MessageOutboxStatus.CANCELLED.value
            assert calls["n"] == 0

        failed = _pending(db, "campaign.manual")
        failed.status = MessageOutboxStatus.FAILED.value
        db.flush()
        retried = retry_outbox_item(db, failed.id)
        assert retried is not None
        retried = send_outbox_item_now(db, retried)
        assert retried.status == MessageOutboxStatus.CANCELLED.value
        assert calls["n"] == 0

        try:
            dispatch_whatsapp(
                db,
                phone=PHONE,
                body=BODY,
                event_type="pos.receipt_whatsapp",
            )
        except ReceiptWhatsAppError:
            pass
        assert calls["n"] == 0

        job = _DispatchJob(
            channel="whatsapp",
            body=BODY,
            phone=PHONE,
            event_type="hotel.booking_confirmed",
            customer_id=None,
            meta={},
            provider="textmebot",
            webhook_url="",
            webhook_method="POST",
            webhook_param="text",
            use_n8n=False,
            bot_token="",
            textmebot_base_url="http://api.textmebot.com/send.php",
            textmebot_apikey="test-key-hotel",
            whatsapp_channel="hotel",
            country_code="218",
            admin_phone="",
            telegram_chat_id=None,
        )
        try:
            _execute_dispatch_job(db, job)
            raise AssertionError("expected suppress")
        except WhatsAppOutboundSuppressed:
            pass
        assert calls["n"] == 0
        _assert_no_secrets(caplog)


def test_enabled_allows_mocked_http(monkeypatch):
    calls = _http_counter(monkeypatch)
    for db in _db():
        _arm(db, enabled=True)
        result = send_textmebot_guarded(
            db,
            source="gateway.enabled",
            base_url="http://api.textmebot.com/send.php",
            apikey="test-key",
            recipient="+218912345678",
            text=BODY,
        )
        assert result.ok is True
        assert result.suppressed is False
        assert calls["n"] >= 1
        before = calls["n"]
        row = _pending(db, "campaign.manual")
        row = send_outbox_item_now(db, row)
        assert row.status == MessageOutboxStatus.SENT.value
        assert calls["n"] > before

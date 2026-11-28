"""آخر بوابة قبل TextMeBot: لا HTTP إلا بعد فحص messaging_enabled."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy.orm import Session

from modules.messaging.providers.textmebot import (
    TextMeBotButton,
    run_with_http_permit,
    send_textmebot,
    send_textmebot_with_fallback,
)

LOG = logging.getLogger("messaging.textmebot")


class WhatsAppOutboundSuppressed(RuntimeError):
    """الإرسال موقوف بالمفتاح العام — لا يُعاد إرساله تلقائياً."""


@dataclass(frozen=True)
class TextMeBotGatewayResult:
    ok: bool
    suppressed: bool
    raw: str = ""
    reason: str = ""


def _safe_source(raw: str | None) -> str:
    text = re.sub(r"\d{6,}", "", raw or "")
    cleaned = "".join(ch if ch.isalnum() or ch in "._:-" else "_" for ch in text)
    cleaned = cleaned.strip("._")[:64]
    return cleaned or "app"


def messaging_enabled_fail_closed(db: Session) -> bool:
    """True فقط إذا قُرئ المفتاح بنجاح وكان مفعّلاً. أي خطأ = إيقاف."""
    try:
        from modules.messaging.service import messaging_enabled

        return bool(messaging_enabled(db))
    except Exception:
        return False


def _suppressed(source: str) -> TextMeBotGatewayResult:
    LOG.info(
        "WHATSAPP_OUTBOUND_SUPPRESSED source=%s reason=global_disabled",
        _safe_source(source),
    )
    return TextMeBotGatewayResult(ok=False, suppressed=True, reason="global_disabled")


def send_textmebot_guarded(
    db: Session,
    *,
    source: str = "app",
    base_url: str,
    apikey: str,
    recipient: str,
    text: str,
    file_url: str | None = None,
    document_url: str | None = None,
    document_filename: str | None = None,
    buttons: list[TextMeBotButton] | None = None,
    copycode: str | None = None,
    copytext: str | None = None,
    timeout: float = 45,
) -> TextMeBotGatewayResult:
    if not messaging_enabled_fail_closed(db):
        return _suppressed(source)

    def _send() -> str:
        return send_textmebot(
            base_url=base_url,
            apikey=apikey,
            recipient=recipient,
            text=text,
            file_url=file_url,
            document_url=document_url,
            document_filename=document_filename,
            buttons=buttons,
            copycode=copycode,
            copytext=copytext,
            timeout=timeout,
        )

    raw = run_with_http_permit(_send)
    return TextMeBotGatewayResult(ok=True, suppressed=False, raw=raw or "")


def send_textmebot_with_fallback_guarded(
    db: Session,
    *,
    source: str = "outbox",
    base_url: str,
    apikey: str,
    recipient: str,
    text: str,
    file_url: str | None = None,
    document_url: str | None = None,
    document_filename: str | None = None,
    buttons: list[TextMeBotButton] | None = None,
    copycode: str | None = None,
    copytext: str | None = None,
    timeout: float = 45,
) -> TextMeBotGatewayResult:
    if not messaging_enabled_fail_closed(db):
        return _suppressed(source)

    def _send() -> str:
        return send_textmebot_with_fallback(
            base_url=base_url,
            apikey=apikey,
            recipient=recipient,
            text=text,
            file_url=file_url,
            document_url=document_url,
            document_filename=document_filename,
            buttons=buttons,
            copycode=copycode,
            copytext=copytext,
            timeout=timeout,
        )

    raw = run_with_http_permit(_send)
    return TextMeBotGatewayResult(ok=True, suppressed=False, raw=raw or "")

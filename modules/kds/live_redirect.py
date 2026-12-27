"""توجيه شاشة المطبخ المحلية إلى السيرفر الحي بعد التحويل للأونلاين."""
from __future__ import annotations

import logging
import os
from urllib.parse import urlparse

from starlette.requests import Request

_POLL_SUFFIX = "/poll.json"
log = logging.getLogger("kds.live_redirect")


def _normalize_live_base(raw: str | None) -> str:
    """يقبل أصل http/https فقط، بلا مسار وبلا رابط نسبي."""
    value = (raw or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        return ""
    if not parsed.hostname or parsed.username or parsed.password:
        return ""
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        # اسمح بالمسار الفارغ فقط حتى لا يتضاعف /admin/kds
        if parsed.path not in {"", "/"}:
            log.warning("KDS_LIVE_BASE_URL ignored because it includes a path")
            return ""
    host = parsed.hostname.strip().lower()
    if parsed.port:
        return f"{parsed.scheme}://{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}"


def kds_live_base_url() -> str:
    """رابط شاشة المطبخ الحية من البيئة، بلا شرطة أخيرة."""
    raw = ""
    try:
        from infra.config import get_settings

        raw = (getattr(get_settings(), "kds_live_base_url", None) or "").strip()
    except Exception:  # noqa: BLE001
        log.exception("failed to read KDS live base from settings")
        raw = ""
    if not raw:
        raw = (os.environ.get("KDS_LIVE_BASE_URL") or "").strip()
    return _normalize_live_base(raw)


def _request_host(request: Request) -> str:
    return (request.url.hostname or "").strip().lower()


def _this_process_is_live(live_host: str) -> bool:
    """السيرفر الحي نفسه لا يعيد توجيه شاشته حتى لو وصل الطلب بمضيف داخلي."""
    try:
        from modules.settings.service import public_base_url_from_env

        env_base = _normalize_live_base(public_base_url_from_env())
    except Exception:  # noqa: BLE001
        env_base = ""
    env_host = (urlparse(env_base).hostname or "").strip().lower() if env_base else ""
    return bool(env_host and env_host == live_host)


def kds_live_follow_url(request: Request) -> str | None:
    """إن لم تكن هذه العملية هي السيرفر الحي، أرجع رابط صفحة المطبخ الحية."""
    live = kds_live_base_url()
    if not live:
        return None
    live_host = (urlparse(live).hostname or "").strip().lower()
    host = _request_host(request)
    if not live_host:
        return None
    if host and host == live_host:
        return None
    if _this_process_is_live(live_host):
        return None
    path = request.url.path or "/admin/kds"
    if path.endswith(_POLL_SUFFIX):
        path = path[: -len(_POLL_SUFFIX)] or "/admin/kds"
    query = (request.url.query or "").strip()
    target = f"{live}{path}"
    if query:
        target = f"{target}?{query}"
    return target

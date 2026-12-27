"""KDS على الشبكة المحلية يتبع شاشة المطبخ الأونلاين عند ضبط KDS_LIVE_BASE_URL."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

_DB_NAME = f"./tests/test_kds_follow_online_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["SYNC_ENABLED"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import reset_engine  # noqa: E402

LAN_HOST = "192.168.10.82:8011"
ONLINE_HOST = "baytak.baytak.ly"
LIVE_BASE = "https://baytak.baytak.ly"
LAN_HEADERS = {"Host": LAN_HOST}
ONLINE_HEADERS = {"Host": ONLINE_HOST}
_TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "templates" / "admin_kds.html"


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def _set_live_base(value: str | None) -> None:
    # قيمة فارغة تتجاوز ملف .env حتى لا يتسرّب رابط التشغيل الحي إلى اختبار العزل.
    os.environ["KDS_LIVE_BASE_URL"] = "" if value is None else value
    get_settings.cache_clear()


@pytest.fixture
def client():
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    _set_live_base(None)
    _fresh_db()
    app = create_app()
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _set_live_base(None)
        _fresh_db()


def _login(client, username: str = "admin", password: str = "admin123") -> None:
    client.cookies.clear()
    r = client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _location(response) -> str:
    return (response.headers.get("location") or "").strip()


def test_settings_loads_kds_live_base_url_from_environment(monkeypatch):
    """ملف البيئة يضبط KDS_LIVE_BASE_URL حتى لو لم يُنسخ إلى os.environ يدوياً."""
    monkeypatch.setenv("KDS_LIVE_BASE_URL", LIVE_BASE)
    get_settings.cache_clear()
    settings = get_settings()
    assert getattr(settings, "kds_live_base_url", None) == LIVE_BASE
    from modules.kds.live_redirect import kds_live_base_url

    monkeypatch.delenv("KDS_LIVE_BASE_URL", raising=False)
    assert kds_live_base_url() == LIVE_BASE


def test_kds_stays_local_when_live_base_unset(client):
    """بدون KDS_LIVE_BASE_URL تبقى شاشة المطبخ على المضيف المحلي."""
    _set_live_base(None)
    _login(client)
    r = client.get("/admin/kds", headers=LAN_HEADERS, follow_redirects=False)
    assert r.status_code == 200, _location(r)
    assert "text/html" in (r.headers.get("content-type") or "")
    loc = _location(r)
    assert "baytak.baytak.ly" not in loc
    assert not loc.startswith("https://")


def test_lan_kds_redirects_to_online_when_live_base_set(client):
    """مضيف LAN مع KDS_LIVE_BASE_URL يعيد توجيه /admin/kds?section=all إلى الأونلاين."""
    _set_live_base(LIVE_BASE)
    _login(client)
    r = client.get(
        "/admin/kds?section=all",
        headers=LAN_HEADERS,
        follow_redirects=False,
    )
    assert r.status_code == 302, (r.status_code, _location(r), r.headers.get("content-type"))
    assert _location(r) == f"{LIVE_BASE}/admin/kds?section=all"


def test_lan_kds_poll_json_exposes_live_kds_url(client):
    """الاستطلاع يبقى JSON محلياً ويعلن live_kds_url لأن fetch يستخدم redirect:manual."""
    _set_live_base(LIVE_BASE)
    _login(client)
    r = client.get(
        "/admin/kds/poll.json?section=all",
        headers=LAN_HEADERS,
        follow_redirects=False,
    )
    assert r.status_code == 200, _location(r)
    assert (r.headers.get("content-type") or "").startswith("application/json")
    body = r.json()
    live = body.get("live_kds_url")
    assert isinstance(live, str) and live, body
    assert live.startswith(f"{LIVE_BASE}/admin/kds")
    assert "section=all" in live


def test_online_host_kds_does_not_redirect_to_itself(client):
    """على baytak.baytak.ly لا تُعاد شاشة المطبخ إلى نفس المضيف حتى مع KDS_LIVE_BASE_URL."""
    _set_live_base(LIVE_BASE)
    _login(client)
    page = client.get(
        "/admin/kds?section=all",
        headers=ONLINE_HEADERS,
        follow_redirects=False,
    )
    assert page.status_code == 200, _location(page)
    loc = _location(page)
    assert LIVE_BASE not in loc
    assert ONLINE_HOST not in loc
    poll = client.get(
        "/admin/kds/poll.json?section=all",
        headers=ONLINE_HEADERS,
        follow_redirects=False,
    )
    assert poll.status_code == 200, _location(poll)
    live = (poll.json() or {}).get("live_kds_url") or ""
    assert ONLINE_HOST not in str(live)


def test_kds_poll_json_keeps_pending_count_and_board_sig(client):
    """حقول الاستطلاع الحالية pending_count و board_sig تبقى موجودة."""
    _set_live_base(LIVE_BASE)
    _login(client)
    r = client.get(
        "/admin/kds/poll.json",
        headers=LAN_HEADERS,
        follow_redirects=False,
    )
    assert r.status_code == 200, _location(r)
    body = r.json()
    assert "pending_count" in body
    assert isinstance(body["pending_count"], int)
    assert "board_sig" in body
    assert isinstance(body["board_sig"], str)


def test_kds_template_navigates_to_live_kds_url_from_poll():
    """الاستطلاع يستخدم redirect:manual لذلك القالب يجب أن ينتقل إلى live_kds_url."""
    src = _TEMPLATE.read_text(encoding="utf-8")
    assert 'fetch("/admin/kds/poll.json"' in src or "fetch('/admin/kds/poll.json'" in src or 'fetch("/admin/kds/poll.json" +' in src
    assert 'redirect: "manual"' in src or "redirect: 'manual'" in src
    assert "live_kds_url" in src
    poll_idx = src.find("function pollSound")
    assert poll_idx != -1
    poll_src = src[poll_idx : poll_idx + 2200]
    assert "live_kds_url" in poll_src
    assert "window.location.search" in poll_src
    navigates = (
        "window.location" in poll_src
        or "location.href" in poll_src
        or "location.replace" in poll_src
        or "location.assign" in poll_src
    )
    assert navigates, "pollSound must navigate to live_kds_url when present"


def test_invalid_live_base_does_not_redirect(client):
    """رابط غير مطلق أو نسبي لا يحوّل شاشة المطبخ."""
    _set_live_base("//evil.example")
    _login(client)
    r = client.get("/admin/kds?section=all", headers=LAN_HEADERS, follow_redirects=False)
    assert r.status_code == 200, _location(r)
    poll = client.get("/admin/kds/poll.json", headers=LAN_HEADERS, follow_redirects=False)
    assert poll.status_code == 200
    assert not (poll.json() or {}).get("live_kds_url")


def test_anonymous_lan_kds_still_requires_login(client):
    """حتى مع الرابط الحي تبقى شاشة المطبخ خلف تسجيل الدخول."""
    _set_live_base(LIVE_BASE)
    page = client.get("/admin/kds", headers=LAN_HEADERS, follow_redirects=False)
    assert page.status_code == 302
    assert "/auth/login" in _location(page)
    poll = client.get("/admin/kds/poll.json", headers=LAN_HEADERS, follow_redirects=False)
    assert poll.status_code == 302
    assert "/auth/login" in _location(poll)

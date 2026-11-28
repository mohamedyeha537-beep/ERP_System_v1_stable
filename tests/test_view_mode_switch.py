"""تبديل وضع المطعم/الفندق يحدّث الجلسة والهوية."""
from __future__ import annotations

import os
import uuid

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_view_mode_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import reset_engine  # noqa: E402
from modules.branding.runtime_cache import invalidate_request_brand_cache  # noqa: E402
from modules.platform.business_domain import (  # noqa: E402
    SESSION_VIEW_MODE_KEY,
    ViewMode,
)


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    invalidate_request_brand_cache()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def client():
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    _fresh_db()


def _login(client: TestClient) -> str:
    page = client.get("/auth/login")
    csrf = ""
    if 'name="csrf_token"' in page.text:
        import re

        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
        if m:
            csrf = m.group(1)
    data = {"username": "admin", "password": "admin123"}
    if csrf:
        data["csrf_token"] = csrf
    client.post("/auth/login", data=data, follow_redirects=False)
    dash = client.get("/dashboard")
    m2 = re.search(r'name="csrf_token"\s+value="([^"]+)"', dash.text)
    return m2.group(1) if m2 else csrf


def test_switch_to_hotel_sets_session_and_lands_on_hotel(client: TestClient):
    csrf = _login(client)
    r = client.post(
        "/admin/view-mode",
        data={"mode": "hotel", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    loc = r.headers.get("location") or ""
    assert "/admin/hotel" in loc
    page = client.get("/dashboard", follow_redirects=True)
    assert page.status_code == 200
    assert 'option value="hotel" selected' in page.text.replace("\n", " ") or (
        'value="hotel"' in page.text and "selected" in page.text
    )


def test_switch_view_mode_honors_safe_next(client: TestClient):
    csrf = _login(client)
    r = client.post(
        "/admin/view-mode",
        data={
            "mode": "hotel",
            "csrf_token": csrf,
            "next": "/hotel/settle?tab=breakfast",
        },
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert (r.headers.get("location") or "") == "/hotel/settle?tab=breakfast"

    bad = client.post(
        "/admin/view-mode",
        data={
            "mode": "restaurant",
            "csrf_token": csrf,
            "next": "https://evil.example/phish",
        },
        follow_redirects=False,
    )
    assert bad.status_code in (302, 303)
    assert (bad.headers.get("location") or "") == "/dashboard"
def test_resolve_branding_follows_session_view_mode(client: TestClient):
    _login(client)
    from infra.db import get_session_factory
    from modules.branding.service import resolve_active_branding, save_hotel_branding
    from modules.authz.models import User

    Session = get_session_factory()
    with Session() as db:
        save_hotel_branding(db, hotel_name="بيتك للشقق الفندقية")
        db.commit()
        admin = db.query(User).filter(User.username == "admin").one()
        rest = resolve_active_branding(
            db, user=admin, session={SESSION_VIEW_MODE_KEY: ViewMode.RESTAURANT.value}
        )
        hotel = resolve_active_branding(
            db, user=admin, session={SESSION_VIEW_MODE_KEY: ViewMode.HOTEL.value}
        )
        assert rest.get("identity") == "restaurant"
        assert hotel.get("identity") == "hotel"
        assert "بيتك" in (hotel.get("pos_label") or "")

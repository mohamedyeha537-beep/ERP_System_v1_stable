"""تبويبات الهوية البصرية تعرض القسم الصحيح حسب ?tab=."""
from __future__ import annotations

import os
import re
import uuid

from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_branding_tabs_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import reset_engine  # noqa: E402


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


def _login(client: TestClient) -> None:
    page = client.get("/auth/login")
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    data = {"username": "admin", "password": "admin123"}
    if m:
        data["csrf_token"] = m.group(1)
    client.post("/auth/login", data=data, follow_redirects=False)


def test_branding_tabs_switch_content():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        _login(client)

        shop = client.get("/admin/branding?tab=shop")
        assert shop.status_code == 200
        assert "المتجر الإلكتروني" in shop.text
        assert "هوية المطعم (روف)" not in shop.text
        assert 'href="/admin/branding?tab=shop"' in shop.text
        assert "is-active" in shop.text

        hotel = client.get("/admin/branding?tab=hotel")
        assert hotel.status_code == 200
        assert "هوية الفندق" in hotel.text
        assert "معاينة مباشرة — المطعم" not in hotel.text
        assert "هوية المطعم (روف)" not in hotel.text

        rest = client.get("/admin/branding?tab=restaurant")
        assert rest.status_code == 200
        assert "هوية المطعم (روف)" in rest.text
        assert "معاينة مباشرة — المطعم" in rest.text
    _fresh_db()

"""صفحة إدارة عملاء الفندق من الاستقبال."""
from __future__ import annotations

import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_customers_desk_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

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


@pytest.fixture
def client():
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    _fresh_db()


def _csrf(client: TestClient, path: str = "/admin/hotel/customers") -> str:
    page = client.get(path)
    m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    if not m:
        m = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
    assert m, f"csrf missing on {path}"
    return m.group(1)


def _login(client: TestClient) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def test_hotel_customers_page_loads(client: TestClient) -> None:
    _login(client)
    r = client.get("/admin/hotel/customers", follow_redirects=False)
    assert r.status_code == 200
    assert "إدارة العملاء" in r.text


def test_hotel_customers_add_individual(client: TestClient) -> None:
    _login(client)
    phone = f"09{uuid.uuid4().int % 10**8:08d}"
    token = _csrf(client)
    r = client.post(
        "/admin/hotel/customers/add",
        data={
            "phone": phone,
            "name": "نزيل اختبار",
            "customer_type": "INDIVIDUAL",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    loc = r.headers.get("location", "")
    assert "saved=1" in loc
    page = client.get("/admin/hotel/customers")
    assert phone in page.text

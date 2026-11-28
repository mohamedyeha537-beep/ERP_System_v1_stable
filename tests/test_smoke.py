"""اختبارات دخان أساسية للتأكد من إقلاع التطبيق وعمل نقاط الدخول الأساسية."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "sqlite:///./tests/test.db"
os.environ["SECRET_KEY"] = "test-secret-key-32-characters-long"
os.environ["DEFAULT_ADMIN_USERNAME"] = "admin"
os.environ["DEFAULT_ADMIN_PASSWORD"] = "admin123"

from app.main import create_app
from app.rate_limit import reset_rate_limits_for_tests


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    reset_rate_limits_for_tests()
    yield
    reset_rate_limits_for_tests()


@pytest.fixture
def client():
    app = create_app()
    with TestClient(app) as c:
        yield c


def _csrf_from_page(client: TestClient, path: str = "/auth/login") -> str:
    import re

    page = client.get(path)
    m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    if not m:
        m = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
    assert m, f"csrf_token missing from {path}"
    return m.group(1)


def _login(client: TestClient, username: str = "admin", password: str = "admin123"):
    return client.post(
        "/auth/login",
        data={
            "csrf_token": _csrf_from_page(client),
            "username": username,
            "password": password,
        },
        follow_redirects=False,
    )


def test_health_or_redirect(client: TestClient) -> None:
    """الصفحة الرئيسية تعيد توجيه إلى صفحة الدخول أو تعرض لوحة التحكم."""
    response = client.get("/")
    assert response.status_code in (200, 302)


def test_login_page_loads(client: TestClient) -> None:
    response = client.get("/auth/login")
    assert response.status_code == 200


def test_login_with_default_admin(client: TestClient) -> None:
    response = _login(client)
    assert response.status_code == 302
    assert response.headers.get("location") == "/"


def test_dashboard_after_login(client: TestClient) -> None:
    client.post(
        "/auth/login",
        data={
            "csrf_token": _csrf_from_page(client),
            "username": "admin",
            "password": "admin123",
        },
    )
    response = client.get("/")
    assert response.status_code == 200


def test_gl_pages_after_login(client: TestClient) -> None:
    client.post(
        "/auth/login",
        data={
            "csrf_token": _csrf_from_page(client),
            "username": "admin",
            "password": "admin123",
        },
    )
    for path in (
        "/admin/gl/accounts",
        "/admin/gl/journal",
        "/admin/gl/reports",
    ):
        response = client.get(path)
        assert response.status_code == 200, f"{path} returned {response.status_code}"


def test_gl_fiscal_and_opening_balances(client: TestClient) -> None:
    client.post(
        "/auth/login",
        data={
            "csrf_token": _csrf_from_page(client),
            "username": "admin",
            "password": "admin123",
        },
    )
    assert client.get("/admin/gl/fiscal").status_code == 200
    assert client.post(
        "/admin/gl/fiscal",
        data={
            "csrf_token": _csrf_from_page(client, "/admin/gl/fiscal"),
            "name": "2026",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
        },
        follow_redirects=False,
    ).status_code == 303
    assert client.get("/admin/gl/opening-balances").status_code == 200

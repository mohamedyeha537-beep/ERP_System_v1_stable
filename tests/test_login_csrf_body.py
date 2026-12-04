"""اختبارات تكامل: حفظ POST body عبر CsrfMiddleware + تسجيل الدخول."""
from __future__ import annotations

import os
import re

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "sqlite:///./tests/test.db")
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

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


def _csrf_token(client: TestClient) -> str:
    page = client.get("/auth/login")
    assert page.status_code == 200
    m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert m, "csrf_token missing from login page"
    return m.group(1)


def _login_post(
    client: TestClient,
    *,
    username: str = "admin",
    password: str = "admin123",
    csrf_token: str | None = None,
    follow_redirects: bool = False,
):
    tok = csrf_token if csrf_token is not None else _csrf_token(client)
    data = {"username": username, "password": password}
    if csrf_token is not None or tok:
        data["csrf_token"] = tok
    return client.post(
        "/auth/login",
        data=data,
        follow_redirects=follow_redirects,
    )


class TestLoginBodyPreservation:
    def test_valid_credentials_redirect(self, client: TestClient) -> None:
        resp = _login_post(client)
        assert resp.status_code == 302, resp.text[:500]
        assert resp.headers.get("location") in ("/", "/pos", "/admin/hotel/pin")

    def test_wrong_password_shows_error(self, client: TestClient) -> None:
        resp = _login_post(client, password="wrong-password-xyz")
        assert resp.status_code == 200
        assert "اسم المستخدم أو كلمة المرور غير صحيحة" in resp.text

    def test_empty_username_shows_missing_error(self, client: TestClient) -> None:
        resp = _login_post(client, username="", password="")
        assert resp.status_code == 200
        assert "أدخل اسم المستخدم وكلمة المرور" in resp.text

    def test_missing_csrf_still_allows_login(self, client: TestClient) -> None:
        """تسجيل الدخول مُستثنى من CSRF — لا يُقفل المستخدم بجلسة قديمة."""
        client.get("/auth/login")
        resp = client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        assert resp.status_code == 302, resp.text[:500]

    def test_invalid_csrf_still_allows_login(self, client: TestClient) -> None:
        resp = _login_post(client, csrf_token="invalid-token-12345")
        assert resp.status_code == 302, resp.text[:500]

    def test_session_persists_after_login(self, client: TestClient) -> None:
        _login_post(client, follow_redirects=True)
        home = client.get("/")
        assert home.status_code == 200
        assert "/auth/login" not in str(home.url)

    def test_csrf_header_accepted(self, client: TestClient) -> None:
        page = client.get("/auth/login")
        m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert m
        tok = m.group(1)
        resp = client.post(
            "/auth/login",
            data={"username": "admin", "password": "admin123"},
            headers={"x-csrf-token": tok},
            follow_redirects=False,
        )
        assert resp.status_code == 302


class TestFormPostRegression:
    def test_admin_form_post_body_preserved(self, client: TestClient) -> None:
        """POST إداري بعد تسجيل الدخول — يجب أن يصل النموذج كاملاً."""
        _login_post(client, follow_redirects=True)
        page = client.get("/admin/gl/fiscal")
        assert page.status_code == 200
        m = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        if not m:
            m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert m, "csrf token not found on fiscal page"
        tok = m.group(1)
        resp = client.post(
            "/admin/gl/fiscal",
            data={
                "csrf_token": tok,
                "name": "2026-test",
                "start_date": "2026-01-01",
                "end_date": "2026-12-31",
            },
            follow_redirects=False,
        )
        assert resp.status_code in (302, 303), resp.text[:400]

    def test_multipart_post_body_preserved(self, client: TestClient) -> None:
        """POST multipart مع CSRF — يجب أن يصل الحقل إلى route."""
        page = client.get("/auth/login")
        m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert m
        tok = m.group(1)
        # محاكاة نموذج بسيط multipart
        files = {
            "csrf_token": (None, tok),
            "username": (None, "admin"),
            "password": (None, "admin123"),
        }
        resp = client.post("/auth/login", files=files, follow_redirects=False)
        assert resp.status_code == 302, resp.text[:300]

    def test_qr_order_session_is_not_blocked_by_csrf(self, client: TestClient) -> None:
        """ضيف الطاولة يفتح الجلسة بلا نموذج إدارة، فتظهر قائمة الأصناف."""
        resp = client.post(
            "/api/order/session",
            json={"channel": "table", "location_token": "missing-token"},
        )
        assert "e=csrf" not in resp.text
        assert resp.status_code in (200, 400, 403, 404)

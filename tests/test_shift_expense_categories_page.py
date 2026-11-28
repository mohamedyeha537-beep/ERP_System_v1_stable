"""صفحة بنود مصروف الجلسة لا تنهار عند ربط GL تالف."""
from __future__ import annotations

import json
import os
import re
import uuid

from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_shift_exp_cats_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.pos_shifts.expense_categories import SETTING_KEY  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402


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


def test_categories_page_survives_stale_gl_account_id():
    _fresh_db()
    app = create_app()
    with TestClient(app, raise_server_exceptions=True) as client:
        _login(client)

        db = get_session_factory()()
        try:
            set_setting(
                db,
                SETTING_KEY,
                json.dumps(
                    [
                        {
                            "key": "ops",
                            "label": "تشغيل",
                            "active": True,
                            "kind": "expense",
                            "gl_account_id": 999999,
                        },
                        {
                            "key": "advance",
                            "label": "سلف",
                            "active": True,
                            "kind": "advance",
                            "gl_account_id": None,
                        },
                    ],
                    ensure_ascii=False,
                ),
            )
            db.commit()
        finally:
            db.close()

        resp = client.get("/admin/shift-expense-categories")
        assert resp.status_code == 200
        assert "بنود مصروف الجلسة" in resp.text

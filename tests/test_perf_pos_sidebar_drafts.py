"""انحدار: سياق نقطة البيع يحمّل المسودات المفتوحة مرة واحدة فقط."""
from __future__ import annotations

import os
import uuid
from unittest.mock import MagicMock

import pytest

_DB_NAME = f"./tests/test_perf_pos_drafts_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402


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
def db():
    from fastapi.testclient import TestClient

    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def test_pos_sidebar_light_loads_open_drafts_once(db, monkeypatch):
    from modules.authz.models import User
    from modules.sales import router_web as rw
    from modules.sales import service as sales_svc
    from sqlalchemy import select

    calls = {"n": 0}
    real = sales_svc.list_pos_open_drafts

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(sales_svc, "list_pos_open_drafts", _counting)
    monkeypatch.setattr(rw, "list_pos_open_drafts", _counting)
    monkeypatch.setattr(rw, "_active_tables", lambda _db: [])
    monkeypatch.setattr(rw, "_active_rooms", lambda _db: [])
    monkeypatch.setattr(rw, "_session_pos_shift_id", lambda _req: 1)
    monkeypatch.setattr(
        rw,
        "_open_orders_panel_ctx",
        lambda *_a, **_k: {
            "open_orders_nav": [],
            "orders_hub_rows": [],
            "refund_auth_configured": True,
            "pos_refund_otp_required": False,
            "orders_modal": False,
            "refund_sale_prompt": "",
            "sale_sent_kitchen": False,
            "has_active_sale": False,
            "saved_drivers": [],
            "treasury_pay_methods": [],
        },
    )

    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    request = MagicMock()
    request.headers.get.return_value = ""
    request.session = {}

    ctx = rw._pos_sidebar_ctx(db, user, request, None, light=True)
    assert isinstance(ctx, dict)
    assert calls["n"] == 1


def test_build_table_board_reuses_open_drafts(db, monkeypatch):
    from modules.sales import service as sales_svc

    calls = {"n": 0}

    def _boom(*_a, **_k):
        calls["n"] += 1
        raise AssertionError("must reuse open_drafts")

    monkeypatch.setattr(sales_svc, "list_pos_open_drafts", _boom)
    board = sales_svc.build_table_board(
        db,
        user_id=1,
        pos_shift_id=1,
        tables=[],
        open_drafts=[],
    )
    assert board == []
    assert calls["n"] == 0

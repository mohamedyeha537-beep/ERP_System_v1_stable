"""يثبت أن عدّاد SQL يرى استعلامات DBSession الحقيقية."""
from __future__ import annotations

import os
import uuid

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_sql_instr_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from app.perf_middleware import enable_sql_query_counting, get_sql_query_count, get_sql_total_ms  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from sqlalchemy import text  # noqa: E402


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
    try:
        reset_engine()
    finally:
        _fresh_db()


def test_dbsession_select_increments_query_counter():
    _fresh_db()
    create_app()
    Session = get_session_factory()
    enable_sql_query_counting()
    with Session() as db:
        db.execute(text("SELECT 1"))
    assert get_sql_query_count() >= 1
    assert get_sql_total_ms() > 0


def test_http_request_reports_db_query_count(client: TestClient):
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    count = r.headers.get("x-db-query-count") or r.headers.get("X-DB-Query-Count")
    assert count is not None
    assert int(float(count)) >= 1
    ms = r.headers.get("x-response-time-ms") or r.headers.get("X-Response-Time-Ms")
    assert ms and float(ms) >= 0

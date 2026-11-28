"""انحدار: شارات التنقل/الخزينة يجب ألا تعيد بناء فوليو لكل حجز."""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import event

_DB = f"./tests/test_nav_badge_perf_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["APP_ENV"] = "test"

from app.main import create_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_engine, get_session_factory, reset_engine  # noqa: E402
from modules.customers.wallet_credits import wallet_credits_nav_badge_count  # noqa: E402
from modules.hotel.booking_debts import debts_nav_badge_count  # noqa: E402
from modules.hotel.nav_badges import hotel_nav_badge_counts, invalidate_hotel_nav_badges  # noqa: E402
from modules.payments.treasury_debts_alert import treasury_debts_alert  # noqa: E402


def _fresh() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        try:
            os.remove(_DB + extra)
        except OSError:
            pass


@pytest.fixture
def client():
    _fresh()
    app = create_app()
    with TestClient(app) as c:
        yield c
    invalidate_hotel_nav_badges()
    _fresh()


def test_debts_badge_is_single_query(client: TestClient) -> None:
    engine = get_engine()
    queries: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        Session = get_session_factory()
        with Session() as db:
            n = debts_nav_badge_count(db)
            assert n >= 0
        assert len(queries) <= 3, f"debts badge too many queries: {len(queries)}"
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_wallet_credits_badge_is_single_query(client: TestClient) -> None:
    engine = get_engine()
    queries: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        Session = get_session_factory()
        with Session() as db:
            n = wallet_credits_nav_badge_count(db)
            assert n >= 0
        assert len(queries) <= 3, f"wallet badge queries={len(queries)}"
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_treasury_alert_bounded(client: TestClient) -> None:
    engine = get_engine()
    queries: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        Session = get_session_factory()
        with Session() as db:
            data = treasury_debts_alert(db)
            assert "badge" in data
        assert len(queries) < 10, f"treasury alert queries={len(queries)}"
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_hotel_nav_badges_cache_second_call(client: TestClient) -> None:
    invalidate_hotel_nav_badges()
    Session = get_session_factory()
    engine = get_engine()
    queries: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        with Session() as db:
            hotel_nav_badge_counts(db)
            first = len(queries)
            queries.clear()
            hotel_nav_badge_counts(db)
            second = len(queries)
        assert second == 0, f"cache miss on second call: {second} queries (first={first})"
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_response_time_ms_header(client: TestClient) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "X-Response-Time-Ms" in page.headers

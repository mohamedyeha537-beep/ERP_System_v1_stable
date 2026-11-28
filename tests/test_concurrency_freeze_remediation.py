"""انحدار حادث التجمّد: lookup محدود + استطلاعات بدون كتابة + جلسات تُغلق."""
from __future__ import annotations

import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

_DB_NAME = f"./tests/test_freeze_remediation_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from app.perf_middleware import (  # noqa: E402
    enable_sql_query_counting,
    get_sql_query_count,
    install_sqlalchemy_query_counter,
)
from infra.config import get_settings  # noqa: E402
from infra.db import get_engine, get_session_factory, reset_engine  # noqa: E402
from modules.customers.account_balance import lookup_booking_customers  # noqa: E402
from modules.customers.service import create_customer  # noqa: E402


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
    install_sqlalchemy_query_counter(get_engine())
    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _login(client: TestClient) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


_phone_seq = 0


def _next_phone() -> str:
    global _phone_seq
    _phone_seq += 1
    return f"09{_phone_seq:08d}"


def _seed_customers(n: int = 80) -> None:
    Session = get_session_factory()
    with Session() as db:
        for i in range(n):
            create_customer(
                db,
                phone=_next_phone(),
                name=f"نزيل اختبار {i}",
                company_name=f"شركة {i}" if i % 7 == 0 else None,
            )
        db.commit()


def test_lookup_customer_bounded_results_and_queries(client: TestClient):
    _login(client)
    _seed_customers(80)
    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        rows = lookup_booking_customers(db, q="نزيل", limit=50)
        qcount = get_sql_query_count()
    assert len(rows) <= 20
    # قبل الإصلاح: N× customer_money_balance → عشرات الاستعلامات لكل صف
    assert qcount <= 12, f"lookup SQL too high: {qcount}"

    r = client.get("/admin/hotel/bookings/lookup-customer", params={"q": "نزيل"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is True
    assert len(body.get("results") or []) <= 20
    assert "X-Response-Time-Ms" in r.headers


def test_lookup_short_query_returns_empty(client: TestClient):
    _login(client)
    r = client.get("/admin/hotel/bookings/lookup-customer", params={"q": "ا"})
    assert r.status_code == 200
    assert r.json().get("results") == []


def test_lookup_query_count_stable_with_table_growth(client: TestClient):
    _login(client)
    Session = get_session_factory()

    def _qcount_for(needle: str) -> int:
        with Session() as db:
            enable_sql_query_counting()
            lookup_booking_customers(db, q=needle, limit=20)
            return get_sql_query_count()

    _seed_customers(40)
    q1 = _qcount_for("نزيل")
    _seed_customers(120)
    q2 = _qcount_for("نزيل")
    # نمو الجدول لا يزيد عدد الاستعلامات خطياً
    assert q2 <= q1 + 3, f"query count grew with table size: {q1} -> {q2}"


def test_activity_count_is_get_readonly(client: TestClient):
    _login(client)
    eng = get_engine()
    writes: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        s = (statement or "").lstrip().upper()
        if s.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            writes.append(s[:80])

    event.listen(eng, "before_cursor_execute", _capture)
    try:
        r = client.get("/admin/activity/api/count")
        assert r.status_code == 200
        assert "count" in r.json()
        assert writes == [], f"GET wrote to DB: {writes}"
        assert "X-Response-Time-Ms" in r.headers
    finally:
        event.remove(eng, "before_cursor_execute", _capture)


def test_pos_live_and_kds_get_no_writes_when_unauthenticated_shift(client: TestClient):
    """بدون وردية POS تُرجع 401 — ولا إصلاحات كتابة."""
    _login(client)
    eng = get_engine()
    writes: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        s = (statement or "").lstrip().upper()
        if s.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            writes.append(s[:120])

    event.listen(eng, "before_cursor_execute", _capture)
    try:
        for path in ("/pos/live", "/pos/web-chat-rails", "/pos/kds-rejected.json"):
            writes.clear()
            r = client.get(path)
            # قد يُعاد التوجيه لصفحة الوردية أو 401 JSON/HTML
            assert r.status_code in (200, 302, 401, 303)
            assert writes == [], f"{path} wrote: {writes}"
    finally:
        event.remove(eng, "before_cursor_execute", _capture)


def test_db_session_released_after_request(client: TestClient):
    _login(client)
    client.get("/admin/activity/api/count")
    eng = get_engine()
    pool = eng.pool
    # SQLite NullPool أو QueuePool — المهم ألا تبقى اتصالات معلّقة
    if hasattr(pool, "checkedout"):
        assert pool.checkedout() == 0


def test_frontend_poll_guards_in_templates():
    """حماية الواجهة: إيقاف عند الإخفاء + AbortController + مؤقت واحد."""
    base = open("app/templates/base.html", encoding="utf-8").read()
    assert "visibilityState" in base or "document.hidden" in base
    assert "AbortController" in base
    assert "_baytakActivityBellBound" in base

    pos = open("app/templates/pos.html", encoding="utf-8").read()
    assert "_posLivePollTimer" in pos
    assert "document.hidden" in pos
    assert "AbortController" in pos
    assert "function initPosKdsRejectedAlert" in pos
    assert "function schedulePoll" in pos
    assert "setInterval(pollRejected" not in pos

    booking = open("app/templates/hotel/booking_form.html", encoding="utf-8").read()
    assert "AbortController" in booking
    assert "LOOKUP_DEBOUNCE_MS" in booking
    assert "LOOKUP_MIN_LEN" in booking

    chat = open("app/static/pos_web_chat_alert.js", encoding="utf-8").read()
    assert "document.hidden" in chat
    assert "AbortController" in chat
    assert "inFlight" in chat
    assert "backoffMs" in chat


def test_perf_headers_on_lookup(client: TestClient):
    _login(client)
    r = client.get("/admin/hotel/bookings/lookup-customer", params={"q": "09"})
    assert r.status_code == 200
    assert re.match(r"^\d+(\.\d+)?$", r.headers.get("X-Response-Time-Ms", ""))
    assert "X-DB-Query-Count" in r.headers

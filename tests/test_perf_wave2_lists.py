"""انحدار wave-2: ترقيم القوائم + عدم استدعاء folio لكل صف."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_perf_wave2_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from app.perf_middleware import install_sqlalchemy_query_counter  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_engine, get_session_factory, reset_engine  # noqa: E402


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
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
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


def test_bookings_list_pay_summaries_uses_folio_balance(client: TestClient):
    """قائمة الحجوزات تعرض مستحق الفوليو (إقامة + مطعم + مغسلة)، لا الإقامة وحدها."""
    from modules.hotel import booking_debts as bd
    from modules.hotel.booking_models import HotelBooking
    from modules.hotel.folio import build_guest_account

    Session = get_session_factory()
    with Session() as db:
        out = bd.bookings_list_pay_summaries(db, [])
        assert out == {}
        ids = list(db.scalars(select(HotelBooking.id).limit(3)).all())
        out2 = bd.bookings_list_pay_summaries(db, [int(i) for i in ids])
        assert isinstance(out2, dict)
        for bid, row in out2.items():
            guest = build_guest_account(db, int(bid))
            assert row["due"] == guest.amount_due
            assert row["credit"] == guest.amount_credit


def test_open_debts_summary_skips_folio(client: TestClient, monkeypatch):
    from modules.hotel import booking_debts as bd
    from modules.hotel import folio as folio_mod

    def _boom(*_a, **_k):
        raise AssertionError("open_debts_summary must not call folio")

    monkeypatch.setattr(folio_mod, "booking_balance_due", _boom)
    monkeypatch.setattr(folio_mod, "build_folio", _boom)
    Session = get_session_factory()
    with Session() as db:
        rows, total = bd.open_debts_summary(db)
        assert isinstance(rows, list)
        assert isinstance(total, Decimal)


def test_receivables_build_bounded(client: TestClient):
    from modules.receivables.service import build_receivable_rows

    Session = get_session_factory()
    with Session() as db:
        rows = build_receivable_rows(
            db, only_with_balance=True, limit=5, offset=0
        )
        assert len(rows) <= 5


def test_payables_build_bounded(client: TestClient):
    from modules.payables.service import build_payable_rows
    from modules.payments.models import PurchaseKind

    Session = get_session_factory()
    with Session() as db:
        rows = build_payable_rows(
            db,
            kind=PurchaseKind.INVENTORY,
            only_with_balance=True,
            limit=5,
            offset=0,
        )
        assert len(rows) <= 5


def test_bookings_list_route_pagination(client: TestClient):
    _login(client)
    r = client.get("/admin/hotel/bookings?page=1&page_size=10")
    assert r.status_code == 200
    assert "X-Response-Time-Ms" in r.headers or "x-response-time-ms" in {
        k.lower() for k in r.headers.keys()
    }


def test_receivables_route_pagination(client: TestClient):
    _login(client)
    r = client.get("/reports/receivables?page=1&page_size=10&balance_only=1")
    assert r.status_code in (200, 302)


def test_payables_route_pagination(client: TestClient):
    _login(client)
    r = client.get("/reports/payables?page=1&page_size=10")
    assert r.status_code == 200


def test_gl_journal_paginated(client: TestClient):
    _login(client)
    r = client.get("/admin/gl/journal?page=0&limit=25")
    assert r.status_code in (200, 302, 403)


def test_activity_count_headers(client: TestClient):
    _login(client)
    r = client.get("/admin/activity/api/count")
    assert r.status_code == 200
    assert "max-age" in (r.headers.get("Cache-Control") or "").lower()
    assert any(k.lower() == "x-response-time-ms" for k in r.headers.keys())


def test_hotel_open_balances_no_folio_per_row(client: TestClient, monkeypatch):
    from modules.hotel import bookings_report as br
    from modules.hotel import folio as folio_mod

    def _boom(*_a, **_k):
        raise AssertionError("hotel_open_balances must not call build_folio")

    monkeypatch.setattr(folio_mod, "build_folio", _boom)
    Session = get_session_factory()
    with Session() as db:
        rows, summary = br.hotel_open_balances(db)
        assert isinstance(rows, list)
        assert summary.booking_count == len(rows)

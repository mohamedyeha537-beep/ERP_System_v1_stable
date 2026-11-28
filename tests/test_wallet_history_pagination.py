"""ترقيم حركات المحفظة وفترات الأرشفة (عرض فقط)."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

_DB_NAME = f"./tests/test_wallet_history_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import (  # noqa: E402
    CustomerWalletTransaction,
    WalletTxnKind,
)
from modules.customers.service import (  # noqa: E402
    _wallet_period_bounds,
    create_customer,
    list_wallet_archive_periods,
    list_wallet_transactions_page,
)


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
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def _phone() -> str:
    return f"091{uuid.uuid4().int % 10_000_000:07d}"[:10]


def test_wallet_period_bounds_year_half_quarter():
    start, end = _wallet_period_bounds("year-2024")
    assert start == datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert end == datetime(2025, 1, 1, tzinfo=timezone.utc)

    start, end = _wallet_period_bounds("half-2024-2")
    assert start == datetime(2024, 7, 1, tzinfo=timezone.utc)
    assert end == datetime(2025, 1, 1, tzinfo=timezone.utc)

    start, end = _wallet_period_bounds("quarter-2024-3")
    assert start == datetime(2024, 7, 1, tzinfo=timezone.utc)
    assert end == datetime(2024, 10, 1, tzinfo=timezone.utc)

    start, end = _wallet_period_bounds("all")
    assert start is None and end is None

    start, end = _wallet_period_bounds("recent")
    assert start is not None and end is None
    assert (datetime.now(timezone.utc) - start).days >= 364


def test_wallet_history_pagination_and_archive(db):
    c = create_customer(db, phone=_phone(), name="أرشيف محفظة")
    db.flush()
    now = datetime.now(timezone.utc)
    rows = [
        (now - timedelta(days=10), Decimal("100")),
        (now - timedelta(days=40), Decimal("200")),
        (datetime(2023, 3, 15, tzinfo=timezone.utc), Decimal("50")),
        (datetime(2023, 8, 20, tzinfo=timezone.utc), Decimal("75")),
        (datetime(2022, 11, 1, tzinfo=timezone.utc), Decimal("10")),
    ]
    for created, amount in rows:
        db.add(
            CustomerWalletTransaction(
                customer_id=int(c.id),
                kind=WalletTxnKind.TOPUP,
                amount=amount,
                note="test",
                created_at=created,
            )
        )
    db.flush()

    page1 = list_wallet_transactions_page(
        db, int(c.id), page=1, page_size=2, period="all"
    )
    assert page1["total"] == 5
    assert page1["pages"] == 3
    assert len(page1["items"]) == 2
    assert page1["has_next"] is True

    page2 = list_wallet_transactions_page(
        db, int(c.id), page=2, page_size=2, period="all"
    )
    assert len(page2["items"]) == 2
    assert page2["page"] == 2

    recent = list_wallet_transactions_page(
        db, int(c.id), page=1, page_size=25, period="recent"
    )
    assert recent["total"] == 2  # only last 365d

    y2023 = list_wallet_transactions_page(
        db, int(c.id), page=1, page_size=25, period="year-2023"
    )
    assert y2023["total"] == 2

    h1 = list_wallet_transactions_page(
        db, int(c.id), page=1, page_size=25, period="half-2023-1"
    )
    assert h1["total"] == 1
    assert h1["items"][0].amount == Decimal("50")

    q3 = list_wallet_transactions_page(
        db, int(c.id), page=1, page_size=25, period="quarter-2023-3"
    )
    assert q3["total"] == 1
    assert q3["items"][0].amount == Decimal("75")

    periods = list_wallet_archive_periods(db, int(c.id))
    keys = {p["key"] for p in periods}
    assert "recent" in keys and "all" in keys
    assert "year-2023" in keys
    assert "half-2023-1" in keys and "half-2023-2" in keys
    assert "quarter-2023-1" in keys and "quarter-2023-3" in keys
    assert "year-2022" in keys

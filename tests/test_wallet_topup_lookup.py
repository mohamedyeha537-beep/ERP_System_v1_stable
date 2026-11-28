"""بحث أفراد/شركات في صفحة شحن المحفظة."""
from __future__ import annotations

import os
import uuid

import pytest

_DB_NAME = f"./tests/test_wallet_lookup_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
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
    with TestClient(app) as c:
        yield c
    _fresh_db()


def _login(client: TestClient) -> None:
    client.get("/auth/login")
    client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )


def _seed_parties() -> tuple[int, int]:
    Session = get_session_factory()
    with Session() as db:
        ind = create_customer(
            db,
            phone=f"091{uuid.uuid4().int % 10_000_000:07d}"[:10],
            name="نزيل اختبار محفظة",
            customer_type="INDIVIDUAL",
        )
        co = create_customer(
            db,
            phone=f"092{uuid.uuid4().int % 10_000_000:07d}"[:10],
            name="شركة الدار للاختبار",
            customer_type="COMPANY",
            company_name="شركة الدار للاختبار",
        )
        db.commit()
        return int(ind.id), int(co.id)


def test_wallet_topup_page_has_tabs(client: TestClient):
    _login(client)
    r = client.get("/admin/hotel/wallet-topup")
    assert r.status_code == 200
    body = r.text
    assert "wt-tab-individual" in body
    assert "wt-tab-company" in body
    assert "wt-lookup-company" in body
    assert "/admin/hotel/wallet-topup/lookup" in body


def test_wallet_topup_lookup_filters_by_type(client: TestClient):
    _login(client)
    _seed_parties()
    co = client.get(
        "/admin/hotel/wallet-topup/lookup",
        params={"guest_type": "COMPANY", "q": ""},
    )
    assert co.status_code == 200
    co_rows = co.json()["results"]
    assert co_rows
    assert all((row.get("customer_type") or "").upper() == "COMPANY" for row in co_rows)
    assert any("الدار" in (row.get("company_name") or row.get("name") or "") for row in co_rows)

    ind = client.get(
        "/admin/hotel/wallet-topup/lookup",
        params={"guest_type": "INDIVIDUAL", "q": "نزيل"},
    )
    assert ind.status_code == 200
    ind_rows = ind.json()["results"]
    assert ind_rows
    assert all((row.get("customer_type") or "").upper() == "INDIVIDUAL" for row in ind_rows)

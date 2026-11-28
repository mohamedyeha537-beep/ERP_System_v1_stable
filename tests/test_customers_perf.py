"""انحدار أداء قائمة العملاء — ترقيم + استعلامات محدودة + GET للقراءة فقط."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

_DB_NAME = f"./tests/test_customers_perf_{uuid.uuid4().hex[:8]}.db"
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
from modules.customers.models import Customer  # noqa: E402
from modules.customers.service import create_customer  # noqa: E402
from modules.customers.stats import customer_stats, customer_stats_map_for_list  # noqa: E402
from modules.sales.models import Sale, SaleStatus  # noqa: E402

_phone_seq = 0


def _next_phone() -> str:
    global _phone_seq
    _phone_seq += 1
    # 09 + 8 digits
    return f"09{_phone_seq:08d}"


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


def _seed_customers(n: int = 120) -> list[int]:
    Session = get_session_factory()
    ids: list[int] = []
    with Session() as db:
        for i in range(n):
            phone = _next_phone()
            c = create_customer(
                db,
                phone=phone,
                name=f"عميل اختبار {i}",
                customer_type="INDIVIDUAL",
                business_domain="restaurant",
            )
            ids.append(int(c.id))
            if i % 10 == 0:
                db.add(
                    Sale(
                        status=SaleStatus.COMPLETED,
                        total=Decimal("25.000"),
                        customer_id=c.id,
                    )
                )
        db.commit()
    return ids


def test_customers_page_paginates_default_50(client: TestClient) -> None:
    _login(client)
    _seed_customers(120)
    r = client.get("/admin/customers")
    assert r.status_code == 200
    assert "X-Response-Time" in r.headers
    # 50 صف في الجدول تقريباً — لا 120
    assert r.text.count("📋 تفاصيل") == 50
    assert "صفحة 1 من" in r.text
    assert "من أصل 120" in r.text or "120" in r.text


def test_customers_page_size_max_100(client: TestClient) -> None:
    _login(client)
    _seed_customers(150)
    r = client.get("/admin/customers?page_size=500")
    assert r.status_code == 200
    assert r.text.count("📋 تفاصيل") == 100


def test_customers_page_2(client: TestClient) -> None:
    _login(client)
    _seed_customers(120)
    r = client.get("/admin/customers?page=2&page_size=50")
    assert r.status_code == 200
    assert r.text.count("📋 تفاصيل") == 50
    assert "صفحة 2 من" in r.text


def test_customers_search_and_type_filter(client: TestClient) -> None:
    _login(client)
    Session = get_session_factory()
    with Session() as db:
        create_customer(
            db,
            phone=_next_phone(),
            name="بحث خاص فريد",
            customer_type="COMPANY",
            company_name="شركة الاختبار",
            business_domain="restaurant",
        )
        create_customer(
            db,
            phone=_next_phone(),
            name="آخر",
            customer_type="INDIVIDUAL",
            business_domain="restaurant",
        )
        db.commit()
    r = client.get("/admin/customers?q=بحث+خاص")
    assert r.status_code == 200
    assert "بحث خاص فريد" in r.text
    assert r.text.count("📋 تفاصيل") == 1
    r2 = client.get("/admin/customers?type=COMPANY")
    assert r2.status_code == 200
    assert "شركة الاختبار" in r2.text


def test_customers_get_is_readonly_no_repair(client: TestClient) -> None:
    _login(client)
    _seed_customers(5)
    Session = get_session_factory()
    with Session() as db:
        before = db.scalar(select(func.count(Customer.id)))
    # حتى مع ?repair=1 يجب ألا يُنفَّذ backfill من GET
    r = client.get("/admin/customers?repair=1")
    assert r.status_code == 200
    with Session() as db:
        after = db.scalar(select(func.count(Customer.id)))
    assert before == after


def test_customers_sql_query_count_bounded(client: TestClient) -> None:
    _login(client)
    _seed_customers(80)

    engine = get_engine()
    queries: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        r = client.get("/admin/customers")
        assert r.status_code == 200
        # لا ينبغي أن ينمو خطياً مع 80 عميلاً (حد تقريبي آمن للـ CI)
        assert len(queries) < 80, f"too many SQL queries: {len(queries)}"
        assert len(queries) < 45, f"query count still high: {len(queries)}"
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def test_bulk_stats_match_single_for_simple_customer(client: TestClient) -> None:
    _login(client)
    Session = get_session_factory()
    with Session() as db:
        c = create_customer(
            db,
            phone=_next_phone(),
            name="مقارنة إحصاء",
            business_domain="restaurant",
        )
        db.add(
            Sale(
                status=SaleStatus.COMPLETED,
                total=Decimal("40.000"),
                customer_id=c.id,
            )
        )
        db.commit()
        db.refresh(c)
        single = customer_stats(db, c)
        bulk = customer_stats_map_for_list(db, [c])[int(c.id)]
        assert single.purchase_count == bulk.purchase_count
        assert single.sales_total == bulk.sales_total
        assert single.wallet_balance == bulk.wallet_balance
        assert single.points_balance == bulk.points_balance
        # المديونية للقائمة قد تبسّط فوليو الفندق؛ لفواتير مطعم بسيطة يجب التطابق
        assert single.outstanding_debt == bulk.outstanding_debt


def test_customer_detail_still_works(client: TestClient) -> None:
    _login(client)
    Session = get_session_factory()
    with Session() as db:
        c = create_customer(
            db, phone=_next_phone(), name="تفاصيل", business_domain="restaurant"
        )
        db.commit()
        cid = int(c.id)
    r = client.get(f"/admin/customers/{cid}")
    assert r.status_code == 200
    assert "تفاصيل" in r.text


def test_response_time_header(client: TestClient) -> None:
    _login(client)
    r = client.get("/admin/customers")
    assert r.status_code == 200
    assert re.match(r"^\d+(\.\d+)?ms$", r.headers.get("X-Response-Time", ""))

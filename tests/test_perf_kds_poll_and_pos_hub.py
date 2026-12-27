"""أداء: استطلاع KDS ومركز طلبات POS بدون N+1."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

_DB_NAME = f"./tests/test_perf_kds_pos_{uuid.uuid4().hex[:8]}.db"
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
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _login(client) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _seed_pending_tickets(n: int) -> None:
    from modules.sales.models import (
        KitchenTicket,
        Sale,
        SaleSource,
        SaleStatus,
        TicketStatus,
    )

    Session = get_session_factory()
    with Session() as db:
        admin = db.execute(
            __import__("sqlalchemy", fromlist=["select"]).select(
                __import__("modules.authz.models", fromlist=["User"]).User
            ).limit(1)
        ).scalar_one()
        for i in range(n):
            sale = Sale(
                status=SaleStatus.DRAFT,
                source=SaleSource.POS,
                total=Decimal("10.000"),
                created_by_id=admin.id,
                created_at=datetime.now(timezone.utc),
            )
            db.add(sale)
            db.flush()
            db.add(
                KitchenTicket(
                    sale_id=sale.id,
                    status=TicketStatus.PENDING,
                    routing_mode="SCREEN",
                    delivery_status="PENDING",
                )
            )
        db.commit()


def test_kds_poll_query_count_bounded_with_many_pending(client):
    """استطلاع الصوت لا يحمّل كل تذكرة معلّقة باستعلام منفصل."""
    _login(client)
    _seed_pending_tickets(80)
    enable_sql_query_counting()
    r = client.get("/admin/kds/poll.json")
    qcount = get_sql_query_count()
    assert r.status_code == 200
    body = r.json()
    assert body.get("pending_count") >= 80
    assert body.get("pending_max_id", 0) > 0
    # قبل الإصلاح: ~1 استعلام لكل تذكرة معلّقة (+ سياسة/صوت) → 80+
    assert qcount <= 25, f"kds poll SQL too high: {qcount}"


def test_order_status_uses_open_drafts_without_hub(monkeypatch):
    """شريط حالة الطلبات لا يعيد تحميل مركز الطلبات الثقيل عند تمرير المسودات."""
    from modules.sales import pos_order_status as pos_os
    from modules.sales.models import Sale, SaleStatus

    calls = {"hub": 0}

    def _boom(*_a, **_k):
        calls["hub"] += 1
        raise AssertionError("list_pos_shift_orders_hub must not run when open_drafts given")

    monkeypatch.setattr(pos_os, "list_pos_shift_orders_hub", _boom)
    draft = MagicMock(spec=Sale)
    draft.id = 1
    draft.status = SaleStatus.DRAFT
    draft.context_type = MagicMock(value="ROOM")
    draft.external_order_type = None
    draft.sent_to_kitchen_at = None
    draft.served_to_customer_at = None
    draft.lines = [MagicMock()]
    draft.table_id = None
    draft.customer_id = 1
    draft.delivery_zone_id = None
    draft.total = Decimal("5")

    db = MagicMock()
    rows = pos_os.list_order_status_rows(
        db,
        pos_shift_id=1,
        user_id=1,
        current_sale_id=None,
        room_session_ok=True,
        open_drafts=[draft],
        light=False,
    )
    assert calls["hub"] == 0
    assert isinstance(rows, list)


def test_pos_hub_batches_payment_lookups(client, monkeypatch):
    """مركز الطلبات يجمع مدفوعات الفواتير المكتملة بدل استعلام لكل فاتورة."""
    from modules.authz.models import User
    from modules.payments import service as pay_svc
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from modules.sales.models import Sale, SaleSource, SaleStatus
    from modules.sales.pos_orders_hub import list_pos_shift_orders_hub
    from sqlalchemy import select

    _login(client)
    Session = get_session_factory()
    with Session() as db:
        user = db.scalar(select(User).limit(1))
        assert user is not None
        shift = PosShift(
            status=PosShiftStatus.OPEN,
            user_id=user.id,
            opening_cash=Decimal("0"),
            opened_at=datetime.now(timezone.utc),
        )
        db.add(shift)
        db.flush()
        for _i in range(12):
            db.add(
                Sale(
                    status=SaleStatus.COMPLETED,
                    source=SaleSource.POS,
                    total=Decimal("20.000"),
                    created_by_id=user.id,
                    pos_shift_id=shift.id,
                    created_at=datetime.now(timezone.utc),
                )
            )
        db.commit()
        shift_id = int(shift.id)

    single_calls = {"n": 0}
    real_sum = pay_svc.sum_sale_payments

    def _counting_sum(db, sale_id):
        single_calls["n"] += 1
        return real_sum(db, sale_id)

    monkeypatch.setattr(pay_svc, "sum_sale_payments", _counting_sum)
    import modules.sales.pos_orders_hub as hub_mod

    monkeypatch.setattr(hub_mod, "sum_sale_payments", _counting_sum, raising=False)

    with Session() as db:
        user = db.scalar(select(User).limit(1))
        enable_sql_query_counting()
        rows = list_pos_shift_orders_hub(
            db,
            pos_shift_id=shift_id,
            user=user,
            user_id=user.id,
            read_only=True,
            limit=50,
        )
        qcount = get_sql_query_count()
    assert len(rows) >= 1
    assert single_calls["n"] <= 2, f"per-sale payment sums still used: {single_calls['n']}"
    assert qcount <= 80, f"hub SQL too high: {qcount}"

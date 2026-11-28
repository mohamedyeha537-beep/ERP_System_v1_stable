"""أوامر الشراء: إصدار → استلام بلا تجاوز للكمية."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_po_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.inventory.service import get_main_warehouse  # noqa: E402
from modules.payments.models import PaymentMethod  # noqa: E402
from modules.payments.purchase_order_models import PurchaseOrderStatus  # noqa: E402
from modules.payments.purchase_order_service import (  # noqa: E402
    PoLineIn,
    PurchaseOrderError,
    create_purchase_order,
    issue_purchase_order,
    receive_purchase_order,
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


def _seed_product(db) -> Product:
    p = Product(
        name_ar=f"PO-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(p)
    db.flush()
    return p


def test_receive_cannot_exceed_ordered(db) -> None:
    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    prod = _seed_product(db)
    order = create_purchase_order(
        db,
        supplier="مورد اختبار",
        warehouse_id=wh.id,
        lines=[PoLineIn(product_id=prod.id, qty_ordered=Decimal("10"), unit_cost_est=Decimal("5"))],
        user_id=None,
    )
    issue_purchase_order(db, order.id, user_id=None)
    line_id = order.lines[0].id
    with pytest.raises(PurchaseOrderError, match="تتجاوز"):
        receive_purchase_order(
            db,
            order.id,
            receipts=[(line_id, Decimal("10.1"), Decimal("5"))],
            payment_method_id=int(pm.id),
            user_id=None,
            forbid_same_user_as_issuer=False,
        )


def test_sod_issuer_cannot_receive(db) -> None:
    from modules.authz.models import User

    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    issuer = db.scalar(select(User).limit(1))
    assert issuer is not None
    prod = _seed_product(db)
    order = create_purchase_order(
        db,
        supplier="مورد",
        warehouse_id=wh.id,
        lines=[PoLineIn(product_id=prod.id, qty_ordered=Decimal("3"), unit_cost_est=Decimal("2"))],
        user_id=issuer.id,
    )
    issue_purchase_order(db, order.id, user_id=issuer.id)
    line_id = order.lines[0].id
    with pytest.raises(PurchaseOrderError, match="فصل المهام"):
        receive_purchase_order(
            db,
            order.id,
            receipts=[(line_id, Decimal("1"), Decimal("2"))],
            payment_method_id=int(pm.id),
            user_id=issuer.id,
        )


def test_partial_then_full_receive(db) -> None:
    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    prod = _seed_product(db)
    order = create_purchase_order(
        db,
        supplier="مورد",
        warehouse_id=wh.id,
        lines=[PoLineIn(product_id=prod.id, qty_ordered=Decimal("10"), unit_cost_est=Decimal("4"))],
        user_id=None,
    )
    issue_purchase_order(db, order.id, user_id=None)
    line_id = order.lines[0].id
    p1 = receive_purchase_order(
        db,
        order.id,
        receipts=[(line_id, Decimal("4"), Decimal("4.5"))],
        payment_method_id=int(pm.id),
        user_id=None,
        forbid_same_user_as_issuer=False,
    )
    assert p1.po_id == order.id
    db.refresh(order)
    assert order.status == PurchaseOrderStatus.PARTIAL
    p2 = receive_purchase_order(
        db,
        order.id,
        receipts=[(line_id, Decimal("6"), Decimal("4"))],
        payment_method_id=int(pm.id),
        user_id=None,
        forbid_same_user_as_issuer=False,
    )
    assert p2.po_id == order.id
    db.refresh(order)
    assert order.status == PurchaseOrderStatus.RECEIVED
    assert order.lines[0].qty_received == Decimal("10.0000")

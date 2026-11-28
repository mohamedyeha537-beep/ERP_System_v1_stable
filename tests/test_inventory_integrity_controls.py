"""ضوابط مكافحة التلاعب — شراء وهمي، حذف شراء، عتبات مشرف."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_inv_integrity_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.inventory.integrity import (  # noqa: E402
    count_gain_requires_supervisor,
    waste_requires_supervisor,
)
from modules.inventory.models import StockMovementType  # noqa: E402
from modules.inventory.service import apply_movement, get_main_warehouse  # noqa: E402
from modules.payments.models import Purchase, PurchaseKind, PurchaseLine  # noqa: E402
from modules.payments.service import delete_purchase  # noqa: E402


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


def test_waste_threshold_default(db) -> None:
    assert waste_requires_supervisor(db, Decimal("4.999")) is False
    assert waste_requires_supervisor(db, Decimal("5")) is True


def test_count_gain_threshold_default(db) -> None:
    assert count_gain_requires_supervisor(db, Decimal("4")) is False
    assert count_gain_requires_supervisor(db, Decimal("5")) is True


def test_delete_purchase_keep_blocked_without_flag(db) -> None:
    from sqlalchemy import select

    from modules.payments.models import PaymentMethod

    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    p = Product(
        name_ar=f"P-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(p)
    db.flush()
    apply_movement(
        db,
        product_id=p.id,
        quantity_delta=Decimal("10"),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=wh.id,
        note="seed",
    )
    purchase = Purchase(
        kind=PurchaseKind.INVENTORY,
        supplier="S",
        warehouse_id=wh.id,
        amount=Decimal("100"),
        payment_method_id=int(pm.id),
    )
    db.add(purchase)
    db.flush()
    db.add(
        PurchaseLine(
            purchase_id=purchase.id,
            product_id=p.id,
            quantity=Decimal("2"),
            unit_cost=Decimal("50"),
            line_total=Decimal("100"),
        )
    )
    db.flush()
    with pytest.raises(ValueError):
        delete_purchase(db, purchase.id, reverse_stock=False, allow_keep_stock=False)

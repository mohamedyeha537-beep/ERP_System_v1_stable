"""فصل مهام تحويل المخازن — منع اعتماد ذاتي."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_xfer_sod_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.inventory.models import StockMovementType, Warehouse  # noqa: E402
from modules.inventory.service import apply_movement, get_main_warehouse  # noqa: E402
from modules.inventory.transfer_service import (  # noqa: E402
    TransferError,
    approve_transfer_line,
    create_transfer_request_between,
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


def test_creator_cannot_approve_own_transfer(db) -> None:
    users = list(db.scalars(select(User).limit(2)).all())
    assert len(users) >= 1
    creator = users[0]
    main = get_main_warehouse(db)
    dest = Warehouse(name_ar=f"فرع-{uuid.uuid4().hex[:4]}", is_active=True)
    db.add(dest)
    db.flush()
    p = Product(
        name_ar=f"X-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
    )
    db.add(p)
    db.flush()
    apply_movement(
        db,
        product_id=p.id,
        quantity_delta=Decimal("20"),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=main.id,
        note="seed",
    )
    tr = create_transfer_request_between(
        db,
        from_warehouse_id=main.id,
        to_warehouse_id=dest.id,
        lines=[(p.id, Decimal("5"))],
        user_id=creator.id,
    )
    line_id = tr.lines[0].id
    with pytest.raises(TransferError, match="فصل المهام"):
        approve_transfer_line(db, line_id, user_id=creator.id)

"""قائمة الشراء = مكوّنات المخزون فقط — لا منتجات نهائية ولو كان التفعيل قديماً."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_stockable_products_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.catalog.service import (  # noqa: E402
    clear_final_direct_purchase_flags,
    list_stockable_products,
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


def test_list_stockable_excludes_final_even_if_flag_on(db):
    stock = Product(
        name_ar=f"مكون-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
        direct_purchase_enabled=False,
    )
    final = Product(
        name_ar=f"نهائي-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=Decimal("10.000"),
        is_active=True,
        show_in_pos=True,
        direct_purchase_enabled=True,
    )
    db.add_all([stock, final])
    db.flush()

    rows = list_stockable_products(db)
    ids = {int(p.id) for p in rows}
    assert int(stock.id) in ids
    assert int(final.id) not in ids


def test_clear_final_direct_purchase_flags(db):
    final = Product(
        name_ar=f"نهائي-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=Decimal("5.000"),
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(final)
    db.flush()
    n = clear_final_direct_purchase_flags(db)
    assert n >= 1
    db.refresh(final)
    assert final.direct_purchase_enabled is False

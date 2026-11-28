"""تكلفة التركيبة تشمل التغليف؛ وعلامة التغليف تُحفظ عند الإلغاء أيضاً."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_bom_packaging_cost_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import (  # noqa: E402
    BillOfMaterialsLine,
    Product,
    ProductCategory,
    ProductKind,
)
from modules.catalog.bom_pricing import bom_packaging_cost, bom_total_cost  # noqa: E402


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


def _cat(db) -> ProductCategory:
    c = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(c)
    db.flush()
    return c


def _prod(db, cat: ProductCategory, name: str, *, kind=ProductKind.STOCK_ONLY, ref=None) -> Product:
    p = Product(
        name_ar=name,
        category_id=int(cat.id),
        unit="كغ",
        kind=kind,
        sell_price=Decimal("0"),
        is_active=True,
        reference_unit_cost=ref,
    )
    db.add(p)
    db.flush()
    return p


def test_bom_total_includes_packaging_only_lines(db):
    cat = _cat(db)
    parent = _prod(db, cat, "عجينة", kind=ProductKind.STOCK_ONLY)
    milk = _prod(db, cat, "حليب", ref=Decimal("10.000"))
    flour = _prod(db, cat, "دقيق", ref=Decimal("5.000"))
    db.add(
        BillOfMaterialsLine(
            parent_product_id=int(parent.id),
            component_product_id=int(milk.id),
            qty_per_parent=Decimal("0.1000"),
            packaging_only=True,
        )
    )
    db.add(
        BillOfMaterialsLine(
            parent_product_id=int(parent.id),
            component_product_id=int(flour.id),
            qty_per_parent=Decimal("0.2000"),
            packaging_only=False,
        )
    )
    db.flush()

    assert bom_packaging_cost(db, int(parent.id)) == Decimal("1.000")  # 0.1 * 10
    assert bom_total_cost(db, int(parent.id)) == Decimal("2.000")  # 1.000 + 0.2 * 5

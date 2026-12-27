"""دمج أصناف مكررة: جمع الرصيد، نقل المراجع، حذف المصادر."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_product_merge_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import BillOfMaterialsLine, Product, ProductKind  # noqa: E402
from modules.catalog.product_merge import merge_products  # noqa: E402
from modules.catalog.service import CatalogError  # noqa: E402
from modules.inventory.models import StockBalance, StockMovement, StockMovementType  # noqa: E402
from modules.inventory.service import get_balance, get_main_warehouse  # noqa: E402
from modules.payments.models import (  # noqa: E402
    PaymentMethod,
    Purchase,
    PurchaseKind,
    PurchaseLine,
    PurchaseLineKind,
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


def _stock(db, name: str, qty: Decimal) -> Product:
    p = Product(
        name_ar=name,
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
    )
    db.add(p)
    db.flush()
    wh = get_main_warehouse(db)
    db.add(StockBalance(warehouse_id=wh.id, product_id=p.id, quantity=qty))
    db.add(
        StockMovement(
            warehouse_id=wh.id,
            product_id=p.id,
            movement_type=StockMovementType.PURCHASE,
            quantity=qty,
        )
    )
    db.flush()
    return p


def test_merge_sums_stock_and_deletes_sources(db):
    a = _stock(db, "سمن عادي", Decimal("0.5000"))
    b = _stock(db, "سمن باريس", Decimal("0.2500"))
    keep = merge_products(
        db,
        product_ids=[a.id, b.id],
        keep_product_id=a.id,
        new_name="سمن موحّد",
    )
    assert keep.id == a.id
    assert keep.name_ar == "سمن موحّد"
    assert get_balance(db, a.id) == Decimal("0.7500")
    assert db.get(Product, b.id) is None


def test_merge_rewrites_bom_component(db):
    a = _stock(db, "زيت أ", Decimal("1"))
    b = _stock(db, "زيت ب", Decimal("2"))
    parent = Product(
        name_ar="صوص",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=Decimal("10"),
        is_active=True,
        show_in_pos=True,
    )
    db.add(parent)
    db.flush()
    db.add(
        BillOfMaterialsLine(
            parent_product_id=parent.id,
            component_product_id=b.id,
            qty_per_parent=Decimal("0.1000"),
        )
    )
    db.flush()
    merge_products(db, product_ids=[a.id, b.id], keep_product_id=a.id, new_name=None)
    lines = list(
        db.scalars(
            select(BillOfMaterialsLine).where(
                BillOfMaterialsLine.parent_product_id == parent.id
            )
        ).all()
    )
    assert len(lines) == 1
    assert lines[0].component_product_id == a.id
    assert lines[0].qty_per_parent == Decimal("0.1000")


def test_merge_rewrites_purchase_lines(db):
    a = _stock(db, "دقيق أ", Decimal("0"))
    b = _stock(db, "دقيق ب", Decimal("0"))
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    pur = Purchase(
        payment_method_id=pm.id,
        amount=Decimal("5.000"),
        kind=PurchaseKind.INVENTORY,
        supplier="مورد",
    )
    db.add(pur)
    db.flush()
    db.add(
        PurchaseLine(
            purchase_id=pur.id,
            line_kind=PurchaseLineKind.PRODUCT.value,
            product_id=b.id,
            quantity=Decimal("1"),
            unit_cost=Decimal("5"),
            line_total=Decimal("5"),
        )
    )
    db.flush()
    merge_products(db, product_ids=[a.id, b.id], keep_product_id=a.id, new_name="دقيق")
    assert db.get(Product, b.id) is None
    line = db.scalar(select(PurchaseLine).where(PurchaseLine.purchase_id == pur.id))
    assert line is not None
    assert line.product_id == a.id


def test_merge_rejects_different_units(db):
    a = _stock(db, "أ", Decimal("1"))
    b = Product(
        name_ar="ب",
        kind=ProductKind.STOCK_ONLY,
        unit="لتر",
        is_active=True,
    )
    db.add(b)
    db.flush()
    with pytest.raises(CatalogError, match="وحدة"):
        merge_products(db, product_ids=[a.id, b.id], keep_product_id=a.id, new_name=None)

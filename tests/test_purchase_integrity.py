"""ضوابط فواتير الشراء: مرجع فريد، صورة، إلزام PO."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_purch_int_{uuid.uuid4().hex[:8]}.db"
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
from modules.payments.purchase_integrity import (  # noqa: E402
    assert_invoice_image_required,
    assert_po_required_for_stock,
    assert_unique_supplier_invoice_ref,
)
from modules.payments.service import (  # noqa: E402
    InventoryPurchaseLineIn,
    PaymentsError,
    record_inventory_purchase,
)
from modules.settings.service import invalidate_settings_cache, set_setting  # noqa: E402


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


def test_duplicate_supplier_ref_blocked(db) -> None:
    set_setting(db, "purchase_supplier_ref_unique", "1")
    set_setting(db, "purchase_invoice_image_min_amount", "0")
    invalidate_settings_cache()
    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    p = Product(
        name_ar=f"PI-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(p)
    db.flush()
    record_inventory_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد أ",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=p.id, quantity=Decimal("1"), unit_cost=Decimal("10")
            )
        ],
        user_id=None,
        warehouse_id=wh.id,
        supplier_invoice_ref="INV-1",
    )
    with pytest.raises(PaymentsError, match="مسجّل مسبقاً"):
        assert_unique_supplier_invoice_ref(
            db, supplier="مورد أ", supplier_invoice_ref="INV-1"
        )


def test_image_required_above_threshold(db) -> None:
    set_setting(db, "purchase_invoice_image_min_amount", "100")
    invalidate_settings_cache()
    with pytest.raises(PaymentsError, match="صورة فاتورة"):
        assert_invoice_image_required(
            db, amount=Decimal("100"), invoice_image_filename=None
        )
    assert_invoice_image_required(
        db, amount=Decimal("99.999"), invoice_image_filename=None
    )
    assert_invoice_image_required(
        db, amount=Decimal("500"), invoice_image_filename="uploads/x.jpg"
    )


def test_require_po_blocks_free_stock(db) -> None:
    set_setting(db, "inventory_purchase_require_po", "1")
    invalidate_settings_cache()
    with pytest.raises(PaymentsError, match="أمر شراء"):
        assert_po_required_for_stock(db, has_product_lines=True, po_id=None)
    assert_po_required_for_stock(db, has_product_lines=True, po_id=12)
    assert_po_required_for_stock(db, has_product_lines=False, po_id=None)


def test_unit_cost_jump_warning(db) -> None:
    from modules.payments.purchase_integrity import detect_unit_cost_jumps

    set_setting(db, "purchase_unit_cost_jump_pct", "40")
    set_setting(db, "purchase_invoice_image_min_amount", "0")
    invalidate_settings_cache()
    wh = get_main_warehouse(db)
    pm = db.scalar(select(PaymentMethod).limit(1))
    assert pm is not None
    p = Product(
        name_ar=f"Jump-{uuid.uuid4().hex[:5]}",
        kind=ProductKind.STOCK_ONLY,
        unit="kg",
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(p)
    db.flush()
    record_inventory_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=p.id, quantity=Decimal("1"), unit_cost=Decimal("10")
            )
        ],
        user_id=None,
        warehouse_id=wh.id,
    )
    warns = detect_unit_cost_jumps(
        db, lines=[(p.id, Decimal("15"))]
    )
    assert warns
    assert "15" in warns[0]

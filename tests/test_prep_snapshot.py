"""لقطة أمر التجهيز: تجميد البنود واكتشاف التعديل اللاحق."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_prep_snapshot_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.sales.models import SaleSource  # noqa: E402
from modules.sales.prep_snapshot import (  # noqa: E402
    ensure_prep_snapshot,
    sale_prep_divergence,
)
from modules.sales.service import (  # noqa: E402
    add_line_to_sale,
    create_draft_sale,
    load_sale_with_lines,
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


def _product(db, *, price: str = "7.000") -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=f"صنف-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def test_prep_snapshot_detects_line_change_after_print(db):
    sale = create_draft_sale(db, user_id=1, source=SaleSource.POS)
    p1 = _product(db, price="7.000")
    p2 = _product(db, price="25.000")
    add_line_to_sale(db, sale.id, p1.id, Decimal("1"), user_id=1)
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert ensure_prep_snapshot(db, sale, source="prebill_print") is True
    assert ensure_prep_snapshot(db, sale, source="kitchen_send") is False  # لا تُستبدل

    add_line_to_sale(db, sale.id, p2.id, Decimal("2"), user_id=1)
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    div = sale_prep_divergence(sale)
    assert div.diverged is True
    assert div.snapshot_total == "7.000"
    assert Decimal(div.current_total) > Decimal("7.000")
    assert len(div.snapshot_lines) == 1

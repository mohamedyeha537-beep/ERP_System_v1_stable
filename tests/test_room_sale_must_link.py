"""منع إتمام فاتورة شقة بدون ربط برقم شقة."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_room_sale_must_link_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType, RoomCharge  # noqa: E402
from modules.sales.models import SaleContext, SaleStatus  # noqa: E402
from modules.sales.service import (  # noqa: E402
    SalesError,
    add_line_to_sale,
    complete_sale,
    create_draft_sale,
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


def _product(db) -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=f"وجبة-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="طبق",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("25.000"),
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add(p)
    db.flush()
    return p


def _room(db) -> HotelRoom:
    rt = HotelRoomType(
        name_ar=f"ت-{uuid.uuid4().hex[:4]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:3]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    return room


def test_complete_room_sale_without_room_raises(db):
    sale = create_draft_sale(db, user_id=1)
    sale.context_type = SaleContext.ROOM
    prod = _product(db)
    add_line_to_sale(db, sale.id, prod.id, Decimal("1"), user_id=1)
    with pytest.raises(SalesError, match="بدون رقم شقة"):
        complete_sale(db, sale.id, user_id=1, pos_shift_id=None)


def test_complete_room_sale_with_room_creates_charge(db):
    sale = create_draft_sale(db, user_id=1)
    sale.context_type = SaleContext.ROOM
    prod = _product(db)
    room = _room(db)
    add_line_to_sale(db, sale.id, prod.id, Decimal("1"), user_id=1)
    completed = complete_sale(
        db,
        sale.id,
        user_id=1,
        pos_shift_id=None,
        room_id=int(room.id),
        guest_name="نزيل",
    )
    assert completed.status == SaleStatus.COMPLETED
    rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == completed.id))
    assert rc is not None
    assert int(rc.room_id) == int(room.id)

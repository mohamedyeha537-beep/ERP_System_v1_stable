"""سرفيس عيد ميلاد: جلسة البيع فقط، والسعر يحدده الأدمن."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_birthday_service_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.catalog.service import (  # noqa: E402
    BIRTHDAY_SERVICE_NAME,
    CatalogError,
    assert_product_customer_channel_allowed,
    ensure_birthday_service_product,
    pos_visible_product_criteria,
)
from modules.messaging.hermes_catalog import _active_sellable_products  # noqa: E402
from modules.order_qr.service import (  # noqa: E402
    CHANNEL_ROOM,
    CHANNEL_TABLE,
    list_browse_menu_products,
    list_channel_products,
)
from modules.sales.service import SalesError, add_line_to_sale, create_draft_sale  # noqa: E402
from modules.shop.service import list_shop_products  # noqa: E402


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


def _sellable(db, name: str, *, show_in_shop: bool = True, price: str = "12.000") -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=name,
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
        show_in_pos=True,
        show_in_shop=show_in_shop,
    )
    db.add(p)
    db.flush()
    return p


def test_ensure_creates_pos_only_birthday_service_without_price(db) -> None:
    product = ensure_birthday_service_product(db)
    db.flush()
    assert product.name_ar == BIRTHDAY_SERVICE_NAME
    assert product.kind == ProductKind.FINAL_SELLABLE
    assert product.is_active is True
    assert product.show_in_pos is True
    assert product.show_in_shop is False
    assert product.pos_only is True
    assert product.sell_price is None
    assert product.category_id is not None
    cat = db.get(ProductCategory, product.category_id)
    assert cat is not None
    assert cat.name_ar == BIRTHDAY_SERVICE_NAME
    assert cat.show_in_pos is True
    assert cat.show_in_shop is False
    assert cat.show_in_table_menu is False
    assert cat.show_in_room_menu is False
    assert cat.show_in_browse_menu is False


def test_ensure_does_not_overwrite_admin_price(db) -> None:
    product = ensure_birthday_service_product(db)
    product.sell_price = Decimal("75.000")
    db.flush()
    again = ensure_birthday_service_product(db)
    assert again.id == product.id
    assert Decimal(str(again.sell_price)) == Decimal("75.000")
    assert again.pos_only is True
    assert again.show_in_shop is False
    assert again.show_in_pos is True


def test_birthday_service_visible_in_pos_criteria(db) -> None:
    product = ensure_birthday_service_product(db)
    db.flush()
    ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*pos_visible_product_criteria())).all()
    }
    assert int(product.id) in ids


def test_birthday_service_hidden_from_shop_table_room_browse_and_hermes(db) -> None:
    visible = _sellable(db, "بيتزا ظاهرة", show_in_shop=True)
    table_only = _sellable(db, "عرض طاولة", show_in_shop=False)
    birthday = ensure_birthday_service_product(db)
    birthday.sell_price = Decimal("50.000")
    db.flush()

    shop_ids = {int(p.id) for p in list_shop_products(db)}
    table_ids = {int(p.id) for p in list_channel_products(db, CHANNEL_TABLE)}
    room_ids = {int(p.id) for p in list_channel_products(db, CHANNEL_ROOM)}
    browse_ids = {int(p.id) for p in list_browse_menu_products(db)}
    hermes_ids = {int(p.id) for p in _active_sellable_products(db)}

    assert int(visible.id) in shop_ids
    assert int(visible.id) in table_ids
    assert int(table_only.id) in table_ids
    assert int(table_only.id) in room_ids
    assert int(birthday.id) not in shop_ids
    assert int(birthday.id) not in table_ids
    assert int(birthday.id) not in room_ids
    assert int(birthday.id) not in browse_ids
    assert int(birthday.id) not in hermes_ids


def test_customer_channel_rejects_pos_only_product(db) -> None:
    birthday = ensure_birthday_service_product(db)
    db.flush()
    with pytest.raises(CatalogError, match="جلسة البيع"):
        assert_product_customer_channel_allowed(birthday)


def test_pos_sale_requires_admin_price_then_uses_it(db) -> None:
    birthday = ensure_birthday_service_product(db)
    db.flush()
    sale = create_draft_sale(db, user_id=1)
    with pytest.raises(SalesError, match="سعر"):
        add_line_to_sale(db, sale.id, birthday.id, Decimal("1"), user_id=1)

    birthday.sell_price = Decimal("80.000")
    db.flush()
    add_line_to_sale(db, sale.id, birthday.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert sale.lines
    assert Decimal(str(sale.lines[0].unit_price)) == Decimal("80.000")


def test_stay_portal_listing_excludes_pos_only(db) -> None:
    from modules.catalog.service import stay_portal_product_criteria

    visible = _sellable(db, "عصير نزيل")
    birthday = ensure_birthday_service_product(db)
    birthday.sell_price = Decimal("40.000")
    db.flush()
    ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*stay_portal_product_criteria())).all()
    }
    assert int(visible.id) in ids
    assert int(birthday.id) not in ids

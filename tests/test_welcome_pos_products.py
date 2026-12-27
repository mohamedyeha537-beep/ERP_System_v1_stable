"""welcome drink / welcome food: جلسة البيع فقط، والسعر يحدده الأدمن."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_welcome_pos_{uuid.uuid4().hex[:8]}.db"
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
    WELCOME_CATEGORY_NAME,
    WELCOME_DRINK_NAME,
    WELCOME_DRINK_SKU,
    WELCOME_FOOD_NAME,
    CatalogError,
    assert_product_customer_channel_allowed,
    ensure_welcome_pos_products,
    load_pos_hidden_category_ids,
    pos_visible_product_criteria,
    stay_portal_product_criteria,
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


def _welcome_by_name(products: list[Product], name: str) -> Product:
    match = [p for p in products if p.name_ar == name]
    assert len(match) == 1
    return match[0]


def test_ensure_creates_pos_only_welcome_products_without_price(db) -> None:
    products = ensure_welcome_pos_products(db)
    db.flush()
    drink = _welcome_by_name(products, WELCOME_DRINK_NAME)
    food = _welcome_by_name(products, WELCOME_FOOD_NAME)
    for product in (drink, food):
        assert product.kind == ProductKind.FINAL_SELLABLE
        assert product.is_active is True
        assert product.show_in_pos is True
        assert product.show_in_shop is False
        assert product.pos_only is True
        assert product.sell_price is None
        assert product.category_id is not None
    cat = db.get(ProductCategory, drink.category_id)
    assert cat is not None
    assert cat.name_ar == WELCOME_CATEGORY_NAME
    assert cat.show_in_pos is True
    assert cat.show_in_shop is False
    assert cat.show_in_table_menu is False
    assert cat.show_in_room_menu is False
    assert cat.show_in_browse_menu is False
    assert food.category_id == drink.category_id


def test_ensure_does_not_overwrite_admin_price(db) -> None:
    products = ensure_welcome_pos_products(db)
    drink = _welcome_by_name(products, WELCOME_DRINK_NAME)
    food = _welcome_by_name(products, WELCOME_FOOD_NAME)
    drink.sell_price = Decimal("5.000")
    food.sell_price = Decimal("8.000")
    db.flush()
    again = ensure_welcome_pos_products(db)
    drink2 = _welcome_by_name(again, WELCOME_DRINK_NAME)
    food2 = _welcome_by_name(again, WELCOME_FOOD_NAME)
    assert drink2.id == drink.id
    assert food2.id == food.id
    assert Decimal(str(drink2.sell_price)) == Decimal("5.000")
    assert Decimal(str(food2.sell_price)) == Decimal("8.000")
    assert drink2.pos_only is True
    assert food2.show_in_shop is False
    assert drink2.show_in_pos is True


def test_welcome_products_visible_in_pos_criteria(db) -> None:
    products = ensure_welcome_pos_products(db)
    db.flush()
    hidden = load_pos_hidden_category_ids(db)
    ids = {
        int(p.id)
        for p in db.scalars(
            select(Product).where(*pos_visible_product_criteria(hidden_category_ids=hidden))
        ).all()
    }
    for product in products:
        assert int(product.id) in ids
        assert product.category_id not in hidden


def test_welcome_products_hidden_from_shop_table_room_browse_and_hermes(db) -> None:
    visible = _sellable(db, "بيتزا ظاهرة", show_in_shop=True)
    table_only = _sellable(db, "عرض طاولة", show_in_shop=False)
    welcome = ensure_welcome_pos_products(db)
    for product in welcome:
        product.sell_price = Decimal("1.000")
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
    for product in welcome:
        assert int(product.id) not in shop_ids
        assert int(product.id) not in table_ids
        assert int(product.id) not in room_ids
        assert int(product.id) not in browse_ids
        assert int(product.id) not in hermes_ids


def test_customer_channel_rejects_welcome_products(db) -> None:
    products = ensure_welcome_pos_products(db)
    db.flush()
    for product in products:
        with pytest.raises(CatalogError, match="جلسة البيع"):
            assert_product_customer_channel_allowed(product)


def test_pos_sale_requires_admin_price_then_uses_it(db) -> None:
    products = ensure_welcome_pos_products(db)
    drink = _welcome_by_name(products, WELCOME_DRINK_NAME)
    db.flush()
    sale = create_draft_sale(db, user_id=1)
    with pytest.raises(SalesError, match="سعر"):
        add_line_to_sale(db, sale.id, drink.id, Decimal("1"), user_id=1)

    drink.sell_price = Decimal("0.000")
    db.flush()
    add_line_to_sale(db, sale.id, drink.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert sale.lines
    assert Decimal(str(sale.lines[0].unit_price)) == Decimal("0.000")


def test_ensure_moves_existing_welcome_sku_into_pos_category(db) -> None:
    seeded = ensure_welcome_pos_products(db)
    existing = _welcome_by_name(seeded, WELCOME_DRINK_NAME)
    hidden = ProductCategory(
        name_ar="مواد مستهلكة تجريبية",
        show_in_pos=False,
        show_in_shop=False,
    )
    db.add(hidden)
    db.flush()
    existing.sell_price = Decimal("3.000")
    existing.show_in_pos = False
    existing.show_in_shop = True
    existing.pos_only = False
    existing.category_id = int(hidden.id)
    db.flush()

    products = ensure_welcome_pos_products(db)
    drink = _welcome_by_name(products, WELCOME_DRINK_NAME)
    db.flush()
    db.refresh(drink)
    cat = db.get(ProductCategory, drink.category_id)
    hidden_ids = load_pos_hidden_category_ids(db)
    assert drink.id == existing.id
    assert Decimal(str(drink.sell_price)) == Decimal("3.000")
    assert cat is not None
    assert cat.name_ar == WELCOME_CATEGORY_NAME
    assert cat.show_in_pos is True
    assert drink.category_id not in hidden_ids
    assert drink.show_in_pos is True
    assert drink.pos_only is True


def test_ensure_renames_cashier_welcome_and_hides_extra_tarhib_from_pos(db) -> None:
    legacy = ProductCategory(
        name_ar="ترحيب الكاشير",
        parent_id=None,
        show_in_pos=True,
        show_in_shop=False,
        show_in_table_menu=False,
        show_in_room_menu=False,
        show_in_browse_menu=False,
    )
    extra = ProductCategory(
        name_ar="ترحيب",
        parent_id=None,
        show_in_pos=True,
        show_in_shop=True,
        show_in_table_menu=True,
        show_in_room_menu=True,
        show_in_browse_menu=True,
    )
    db.add(legacy)
    db.add(extra)
    db.flush()
    guest = Product(
        name_ar="عصير ترحيب عام",
        category_id=int(extra.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("7.000"),
        is_active=True,
        show_in_pos=True,
        show_in_shop=True,
    )
    db.add(guest)
    db.flush()

    products = ensure_welcome_pos_products(db)
    db.flush()
    db.refresh(legacy)
    db.refresh(extra)
    db.refresh(guest)
    drink = _welcome_by_name(products, WELCOME_DRINK_NAME)
    assert legacy.name_ar == "ترحيب"
    assert WELCOME_CATEGORY_NAME == "ترحيب"
    assert drink.category_id == legacy.id
    assert extra.show_in_pos is False
    assert extra.show_in_shop is True
    assert guest.category_id == extra.id
    shop_ids = {int(p.id) for p in list_shop_products(db)}
    assert int(guest.id) in shop_ids
    pos_roots = list(
        db.scalars(
            select(ProductCategory).where(
                ProductCategory.parent_id.is_(None),
                ProductCategory.show_in_pos.is_(True),
                ProductCategory.name_ar == "ترحيب",
            )
        ).all()
    )
    assert len(pos_roots) == 1
    assert pos_roots[0].id == legacy.id


def test_stay_portal_listing_excludes_welcome_products(db) -> None:
    visible = _sellable(db, "عصير نزيل")
    welcome = ensure_welcome_pos_products(db)
    for product in welcome:
        product.sell_price = Decimal("2.000")
    db.flush()
    ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*stay_portal_product_criteria())).all()
    }
    assert int(visible.id) in ids
    for product in welcome:
        assert int(product.id) not in ids

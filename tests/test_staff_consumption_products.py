"""وجبة الموظفين وقهوة الموظفين: خصم مخزون بلا إيراد كاشير، مع تقرير تكلفة."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_staff_consumption_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import (  # noqa: E402
    BillOfMaterialsLine,
    Product,
    ProductCategory,
    ProductKind,
)
from modules.catalog.service import (  # noqa: E402
    CatalogError,
    assert_product_customer_channel_allowed,
    pos_visible_product_criteria,
    stay_portal_product_criteria,
)
from modules.catalog.staff_consumption import (  # noqa: E402
    STAFF_COFFEE_NAME,
    STAFF_COFFEE_SKU,
    STAFF_CONSUMPTION_CATEGORY,
    STAFF_MEAL_NAME,
    STAFF_MEAL_SKU,
    ensure_staff_consumption_products,
    product_is_staff_consumption,
)
from modules.refunds.service import create_sale_return  # noqa: E402
from modules.hr.meal_allowance import (  # noqa: E402
    STAFF_MEAL_PAYMENT_METHOD_NAME,
    ensure_staff_meal_payment_method,
)
from modules.inventory.models import StockMovementType  # noqa: E402
from modules.inventory.service import apply_movement, get_balance, get_main_warehouse  # noqa: E402
from modules.messaging.hermes_catalog import _active_sellable_products  # noqa: E402
from modules.order_qr.service import (  # noqa: E402
    CHANNEL_ROOM,
    CHANNEL_TABLE,
    list_browse_menu_products,
    list_channel_products,
)
from modules.payments.models import PaymentMethod  # noqa: E402
from modules.pos_shifts.service import compute_shift_financial_summary, open_shift  # noqa: E402
from modules.reporting.queries import sales_summary  # noqa: E402
from modules.reporting.staff_consumption import build_staff_consumption_report  # noqa: E402
from modules.sales.models import SaleStatus  # noqa: E402
from modules.sales.service import (  # noqa: E402
    SalesError,
    add_or_increment_line_to_sale,
    adjust_line_quantity,
    complete_sale,
    create_draft_sale,
)
from modules.shop.service import list_shop_products  # noqa: E402


def _fresh_db() -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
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
def app_db():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield app, client, session
            session.rollback()
    _fresh_db()


@pytest.fixture
def db(app_db):
    _app, _client, session = app_db
    return session


def _by_name(products: list[Product], name: str) -> Product:
    match = [p for p in products if p.name_ar == name]
    assert len(match) == 1
    return match[0]


def _sellable(db, name: str, *, price: str = "12.000") -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    product = Product(
        name_ar=name,
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
        show_in_pos=True,
        show_in_shop=True,
    )
    db.add(product)
    db.flush()
    return product


def _seed_stock(db, product: Product, qty: str = "20") -> None:
    warehouse = get_main_warehouse(db)
    apply_movement(
        db,
        product_id=int(product.id),
        quantity_delta=Decimal(qty),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=int(warehouse.id),
        note="seed-staff",
    )
    db.flush()


def _login(client: TestClient) -> None:
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    login = client.post(
        "/auth/login",
        data={
            "username": "admin",
            "password": "admin123",
            "csrf_token": token.group(1),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)


def test_ensure_creates_pos_only_staff_products_without_cost(db) -> None:
    products = ensure_staff_consumption_products(db)
    db.flush()
    meal = _by_name(products, STAFF_MEAL_NAME)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    for product in (meal, coffee):
        assert product.kind == ProductKind.FINAL_SELLABLE
        assert product.is_active is True
        assert product.show_in_pos is True
        assert product.show_in_shop is False
        assert product.pos_only is True
        assert product.sell_price is None
        assert product_is_staff_consumption(product)
        assert product.category_id is not None
    cat = db.get(ProductCategory, meal.category_id)
    assert cat is not None
    assert cat.name_ar == STAFF_CONSUMPTION_CATEGORY
    assert cat.show_in_pos is True
    assert cat.show_in_shop is False
    assert cat.show_in_table_menu is False
    assert cat.show_in_room_menu is False
    assert coffee.category_id == meal.category_id


def test_ensure_does_not_overwrite_admin_cost(db) -> None:
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    meal.sell_price = Decimal("7.500")
    coffee.sell_price = Decimal("2.000")
    db.flush()
    again = ensure_staff_consumption_products(db)
    meal2 = _by_name(again, STAFF_MEAL_NAME)
    coffee2 = _by_name(again, STAFF_COFFEE_NAME)
    assert meal2.id == meal.id
    assert coffee2.id == coffee.id
    assert Decimal(str(meal2.sell_price)) == Decimal("7.500")
    assert Decimal(str(coffee2.sell_price)) == Decimal("2.000")


def test_staff_products_visible_in_pos_and_hidden_from_customer_channels(db) -> None:
    visible = _sellable(db, "بيتزا ظاهرة")
    staff = ensure_staff_consumption_products(db)
    for product in staff:
        product.sell_price = Decimal("3.000")
    db.flush()
    pos_ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*pos_visible_product_criteria())).all()
    }
    shop_ids = {int(p.id) for p in list_shop_products(db)}
    table_ids = {int(p.id) for p in list_channel_products(db, CHANNEL_TABLE)}
    room_ids = {int(p.id) for p in list_channel_products(db, CHANNEL_ROOM)}
    browse_ids = {int(p.id) for p in list_browse_menu_products(db)}
    hermes_ids = {int(p.id) for p in _active_sellable_products(db)}
    stay_ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*stay_portal_product_criteria())).all()
    }
    assert int(visible.id) in pos_ids
    assert int(visible.id) in shop_ids
    for product in staff:
        assert int(product.id) in pos_ids
        assert int(product.id) not in shop_ids
        assert int(product.id) not in table_ids
        assert int(product.id) not in room_ids
        assert int(product.id) not in browse_ids
        assert int(product.id) not in hermes_ids
        assert int(product.id) not in stay_ids
        with pytest.raises(CatalogError, match="جلسة البيع"):
            assert_product_customer_channel_allowed(product)


def test_staff_sale_requires_admin_cost_and_does_not_charge_cashier(db) -> None:
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    db.flush()
    sale = create_draft_sale(db, user_id=1)
    with pytest.raises(SalesError, match="تكلفة"):
        add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("1"), user_id=1)

    meal.sell_price = Decimal("6.500")
    db.flush()
    add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("2"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert sale.lines
    line = sale.lines[0]
    assert Decimal(str(line.unit_price)) == Decimal("6.500")
    assert Decimal(str(line.line_total)) == Decimal("0.000")
    assert Decimal(str(sale.total)) == Decimal("0.000")

    adjust_line_quantity(db, sale.id, line.id, Decimal("1"))
    db.flush()
    db.refresh(sale)
    line = sale.lines[0]
    assert Decimal(str(line.quantity)) == Decimal("3.0000")
    assert Decimal(str(line.line_total)) == Decimal("0.000")
    assert Decimal(str(sale.total)) == Decimal("0.000")


def test_mixed_sale_charges_guest_item_only(db) -> None:
    guest = _sellable(db, "عصير زبون", price="10.000")
    products = ensure_staff_consumption_products(db)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    coffee.sell_price = Decimal("1.750")
    db.flush()
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, guest.id, Decimal("1"), user_id=1)
    add_or_increment_line_to_sale(db, sale.id, coffee.id, Decimal("2"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert Decimal(str(sale.total)) == Decimal("10.000")
    staff_line = next(ln for ln in sale.lines if ln.product_id == coffee.id)
    assert Decimal(str(staff_line.unit_price)) == Decimal("1.750")
    assert Decimal(str(staff_line.line_total)) == Decimal("0.000")


def test_complete_staff_sale_deducts_recipe_stock_and_keeps_revenue_zero(db) -> None:
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    meal.sell_price = Decimal("8.000")
    rice = Product(
        name_ar="أرز موظفين",
        unit="قطعة",
        kind=ProductKind.STOCK_ONLY,
        is_active=True,
    )
    db.add(rice)
    db.flush()
    db.add(
        BillOfMaterialsLine(
            parent_product_id=int(meal.id),
            component_product_id=int(rice.id),
            qty_per_parent=Decimal("0.2500"),
        )
    )
    db.flush()
    _seed_stock(db, rice, "10")
    before = get_balance(db, int(rice.id))
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("2"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=None)
    db.flush()
    db.refresh(sale)
    after = get_balance(db, int(rice.id))
    assert sale.status == SaleStatus.COMPLETED
    assert Decimal(str(sale.total)) == Decimal("0.000")
    assert after == (before - Decimal("0.5000"))


def test_complete_staff_sale_without_recipe_deducts_the_product_itself(db) -> None:
    products = ensure_staff_consumption_products(db)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    coffee.sell_price = Decimal("1.250")
    db.flush()
    _seed_stock(db, coffee, "8")
    before = get_balance(db, int(coffee.id))
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, coffee.id, Decimal("3"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=None)
    db.flush()
    after = get_balance(db, int(coffee.id))
    assert after == (before - Decimal("3.0000"))


def test_staff_cost_excluded_from_sales_revenue_and_shift_total(db) -> None:
    guest = _sellable(db, "شاي زبون", price="4.000")
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    meal.sell_price = Decimal("9.000")
    db.flush()
    _seed_stock(db, meal, "5")
    shift = open_shift(db, user_id=1, opening_cash=Decimal("0"))
    sale = create_draft_sale(db, user_id=1, pos_shift_id=shift.id)
    add_or_increment_line_to_sale(db, sale.id, guest.id, Decimal("1"), user_id=1)
    add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("1"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=shift.id)
    db.flush()
    now = datetime.now(timezone.utc)
    summary = sales_summary(db, now - timedelta(days=1), now + timedelta(days=1))
    assert summary.gross_revenue == Decimal("4.000")
    shift_sum = compute_shift_financial_summary(db, int(shift.id))
    assert shift_sum.invoice_sales_total == Decimal("4.000")


def test_staff_consumption_report_filters_period_and_keeps_cost(db) -> None:
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    meal.sell_price = Decimal("5.000")
    coffee.sell_price = Decimal("1.500")
    db.flush()
    _seed_stock(db, meal, "10")
    _seed_stock(db, coffee, "10")

    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("2"), user_id=1)
    add_or_increment_line_to_sale(db, sale.id, coffee.id, Decimal("4"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=None)
    db.flush()

    now = datetime.now(timezone.utc)
    report = build_staff_consumption_report(
        db, now - timedelta(days=1), now + timedelta(days=1)
    )
    assert report.meal_qty == Decimal("2.0000")
    assert report.coffee_qty == Decimal("4.0000")
    assert report.meal_cost == Decimal("10.000")
    assert report.coffee_cost == Decimal("6.000")
    assert report.total_cost == Decimal("16.000")
    assert report.invoice_count == 1

    old = build_staff_consumption_report(
        db, now - timedelta(days=10), now - timedelta(days=8)
    )
    assert old.invoice_count == 0
    assert old.total_cost == Decimal("0.000")


def test_admin_report_page_supports_day_week_month_and_custom(app_db) -> None:
    _app, client, db = app_db
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    meal.sell_price = Decimal("5.000")
    db.flush()
    _seed_stock(db, meal, "4")
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, meal.id, Decimal("1"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=None)
    db.commit()

    blocked = client.get("/reports/staff-consumption", follow_redirects=False)
    assert blocked.status_code in (302, 303, 401)

    _login(client)
    for period in ("day", "week", "month"):
        page = client.get(f"/reports/staff-consumption?period={period}")
        assert page.status_code == 200
        assert "استهلاك وجبات ومشروبات الموظفين" in page.text
        assert "وجبة الموظفين" in page.text
        assert "إجمالي التكلفة" in page.text
        assert "لا يوجد استهلاك" not in page.text

    custom = client.get(
        "/reports/staff-consumption?period=custom&start=2020-01-01&end=2020-01-02"
    )
    assert custom.status_code == 200
    assert "استهلاك وجبات ومشروبات الموظفين" in custom.text
    assert "لا يوجد استهلاك" in custom.text


def test_same_name_without_staff_sku_is_charged_normally(db) -> None:
    impostor = _sellable(db, STAFF_MEAL_NAME, price="11.000")
    db.flush()
    assert product_is_staff_consumption(impostor) is False
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, impostor.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert Decimal(str(sale.total)) == Decimal("11.000")
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    assert meal.id != impostor.id
    assert meal.sku == STAFF_MEAL_SKU


def test_staff_only_return_restocks_and_report_nets_quantity(db) -> None:
    products = ensure_staff_consumption_products(db)
    coffee = _by_name(products, STAFF_COFFEE_NAME)
    coffee.sell_price = Decimal("2.000")
    db.flush()
    _seed_stock(db, coffee, "6")
    sale = create_draft_sale(db, user_id=1)
    add_or_increment_line_to_sale(db, sale.id, coffee.id, Decimal("2"), user_id=1)
    complete_sale(db, sale.id, user_id=1, pos_shift_id=None)
    db.flush()
    db.refresh(sale)
    after_sale = get_balance(db, int(coffee.id))
    line_id = int(sale.lines[0].id)
    create_sale_return(
        db,
        sale_id=int(sale.id),
        lines=[(line_id, Decimal("2"))],
        created_by_id=1,
        reason="إرجاع قهوة موظفين",
    )
    db.flush()
    after_return = get_balance(db, int(coffee.id))
    assert after_return == (after_sale + Decimal("2.0000"))
    now = datetime.now(timezone.utc)
    report = build_staff_consumption_report(
        db, now - timedelta(days=1), now + timedelta(days=1)
    )
    assert report.coffee_qty == Decimal("0.0000")
    assert report.coffee_cost == Decimal("0.000")
    assert report.total_cost == Decimal("0.000")


def test_catalog_cost_save_keeps_staff_product_pos_only(app_db) -> None:
    _app, client, db = app_db
    products = ensure_staff_consumption_products(db)
    meal = _by_name(products, STAFF_MEAL_NAME)
    db.commit()
    _login(client)
    page = client.get(f"/catalog/products/{meal.id}/edit")
    assert page.status_code == 200
    assert "تكلفة الاستهلاك" in page.text
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    saved = client.post(
        f"/catalog/products/{meal.id}/edit",
        data={
            "csrf_token": token.group(1),
            "name_ar": STAFF_MEAL_NAME,
            "sku": STAFF_MEAL_SKU,
            "unit": meal.unit or "قطعة",
            "kind": "FINAL_SELLABLE",
            "sell_price": "4.250",
            "reorder_level": "0",
            "is_active": "on",
            "show_in_pos": "on",
        },
        follow_redirects=False,
    )
    assert saved.status_code in (302, 303), saved.text[:400]
    db.expire_all()
    meal = db.get(Product, meal.id)
    assert meal is not None
    assert Decimal(str(meal.sell_price)) == Decimal("4.250")
    assert meal.pos_only is True
    assert meal.show_in_shop is False
    stay_ids = {
        int(p.id)
        for p in db.scalars(select(Product).where(*stay_portal_product_criteria())).all()
    }
    assert int(meal.id) not in stay_ids


def test_employee_meal_wallet_payment_method_still_seeded(db) -> None:
    method = ensure_staff_meal_payment_method(db)
    db.flush()
    assert method.name_ar == STAFF_MEAL_PAYMENT_METHOD_NAME
    stored = db.scalar(
        select(PaymentMethod).where(PaymentMethod.name_ar == STAFF_MEAL_PAYMENT_METHOD_NAME)
    )
    assert stored is not None

"""تقرير مبيعات الوجبات واستهلاك المخزون وكشف الهدر."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

_DB_NAME = f"./tests/test_meal_consumption_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.datetime_local import now_local  # noqa: E402
from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import (  # noqa: E402
    BillOfMaterialsLine,
    Product,
    ProductCategory,
    ProductKind,
)
from modules.inventory.models import StockBalance, StockMovementType  # noqa: E402
from modules.inventory.service import apply_movement, get_main_warehouse  # noqa: E402
from modules.refunds.models import (  # noqa: E402
    SaleReturn,
    SaleReturnLine,
    SaleReturnMode,
    SaleReturnStatus,
    SaleReturnType,
)
from modules.reporting.meal_consumption import (  # noqa: E402
    build_meal_consumption_report,
    meal_period_bounds,
)
from modules.sales.models import Sale, SaleLine, SaleStatus  # noqa: E402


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
def app_db():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield app, client, session
            session.rollback()
    _fresh_db()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed_grill_world(db):
    grill = ProductCategory(name_ar="مشويات", show_in_pos=True)
    drinks = ProductCategory(name_ar="مشروبات", show_in_pos=True)
    db.add_all([grill, drinks])
    db.flush()
    child = ProductCategory(name_ar="مشويات مشكلة", parent_id=grill.id, show_in_pos=True)
    db.add(child)
    db.flush()

    meat = Product(
        name_ar="لحم مشوي",
        unit="كجم",
        kind=ProductKind.STOCK_ONLY,
        is_active=True,
        show_in_pos=False,
    )
    kebab = Product(
        name_ar="كباب",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("25.000"),
        category_id=grill.id,
        is_active=True,
    )
    mix = Product(
        name_ar="مشويات مشكلة",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("40.000"),
        category_id=child.id,
        is_active=True,
    )
    juice = Product(
        name_ar="عصير",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("8.000"),
        category_id=drinks.id,
        is_active=True,
        direct_purchase_enabled=True,
    )
    db.add_all([meat, kebab, mix, juice])
    db.flush()
    db.add_all(
        [
            BillOfMaterialsLine(
                parent_product_id=kebab.id,
                component_product_id=meat.id,
                qty_per_parent=Decimal("0.2500"),
            ),
            BillOfMaterialsLine(
                parent_product_id=mix.id,
                component_product_id=meat.id,
                qty_per_parent=Decimal("0.4000"),
            ),
        ]
    )
    db.flush()
    wh = get_main_warehouse(db)
    apply_movement(
        db,
        product_id=meat.id,
        quantity_delta=Decimal("10.0000"),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=wh.id,
        note="شراء اختبار",
    )
    apply_movement(
        db,
        product_id=juice.id,
        quantity_delta=Decimal("20.0000"),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=wh.id,
    )
    db.commit()
    return {
        "grill_id": int(grill.id),
        "drinks_id": int(drinks.id),
        "meat_id": int(meat.id),
        "kebab_id": int(kebab.id),
        "mix_id": int(mix.id),
        "juice_id": int(juice.id),
        "warehouse_id": int(wh.id),
    }


def _sell(db, *, product_id: int, qty: Decimal, price: Decimal, created_at=None, deduct=None):
    sale = Sale(
        status=SaleStatus.COMPLETED,
        total=(qty * price).quantize(Decimal("0.001")),
        created_at=created_at or _now(),
    )
    db.add(sale)
    db.flush()
    line = SaleLine(
        sale_id=sale.id,
        product_id=product_id,
        quantity=qty,
        unit_price=price,
        line_total=(qty * price).quantize(Decimal("0.001")),
    )
    db.add(line)
    db.flush()
    if deduct:
        for pid, need in deduct.items():
            apply_movement(
                db,
                product_id=pid,
                quantity_delta=-Decimal(str(need)),
                movement_type=StockMovementType.SALE,
                user_id=None,
                sale_id=sale.id,
                note="خصم بيع اختبار",
            )
    db.commit()
    return sale, line


def _period_now():
    end = _now() + timedelta(hours=1)
    start = _now() - timedelta(hours=2)
    return start, end


def test_last_month_bounds_cover_previous_calendar_month():
    start, end = meal_period_bounds("last_month")
    local_now = now_local()
    this_month = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if this_month.month == 1:
        prev = this_month.replace(year=this_month.year - 1, month=12)
    else:
        prev = this_month.replace(month=this_month.month - 1)
    assert start == prev.astimezone(timezone.utc)
    assert end == this_month.astimezone(timezone.utc)


def test_grill_sales_count_qty_and_ignore_other_categories(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    _sell(
        db,
        product_id=ids["mix_id"],
        qty=Decimal("1"),
        price=Decimal("40.000"),
        deduct={ids["meat_id"]: Decimal("0.4000")},
    )
    _sell(
        db,
        product_id=ids["juice_id"],
        qty=Decimal("3"),
        price=Decimal("8.000"),
        deduct={ids["juice_id"]: Decimal("3")},
    )
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    names = {row.name: row for row in report.meals}
    assert set(names) == {"كباب", "مشويات مشكلة"}
    assert names["كباب"].times_sold == 1
    assert names["كباب"].qty_net == Decimal("2.0000")
    assert names["مشويات مشكلة"].qty_net == Decimal("1.0000")
    assert report.meal_qty_total == Decimal("3.0000")
    assert report.invoice_count == 2


def test_theoretical_bom_and_stock_compare_flags_extra_waste(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("4"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("1.0000")},
    )
    apply_movement(
        db,
        product_id=ids["meat_id"],
        quantity_delta=Decimal("-0.3000"),
        movement_type=StockMovementType.WASTE,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        note="هالك اختبار",
    )
    db.commit()
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert meat.theoretical_selected == Decimal("1.0000")
    assert meat.theoretical_all == Decimal("1.0000")
    assert meat.purchased == Decimal("10.0000")
    assert meat.sale_withdrawn == Decimal("1.0000")
    assert meat.waste == Decimal("0.3000")
    assert meat.remaining == Decimal("8.7000")
    assert meat.unexplained == Decimal("0.0000")
    assert meat.status == "هالك مسجّل"


def test_over_withdrawal_vs_recipe_flags_consumption_gap(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.8000")},
    )
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert meat.theoretical_selected == Decimal("0.5000")
    assert meat.sale_withdrawn == Decimal("0.8000")
    assert meat.recipe_gap == Decimal("0.3000")
    assert meat.unexplained == Decimal("0.3000")
    assert meat.status == "خلل استهلاك"
    assert report.flagged_count >= 1


def test_posted_return_reduces_meal_qty_and_theoretical_use(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    sale, line = _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    ret = SaleReturn(
        original_sale_id=sale.id,
        return_type=SaleReturnType.PARTIAL,
        status=SaleReturnStatus.POSTED,
        mode=SaleReturnMode.NO_PAYMENT,
        total=Decimal("25.000"),
    )
    db.add(ret)
    db.flush()
    db.add(
        SaleReturnLine(
            sale_return_id=ret.id,
            sale_line_id=line.id,
            product_id=ids["kebab_id"],
            quantity=Decimal("1"),
            unit_price=Decimal("25.000"),
            line_total=Decimal("25.000"),
            restock=True,
        )
    )
    apply_movement(
        db,
        product_id=ids["meat_id"],
        quantity_delta=Decimal("0.2500"),
        movement_type=StockMovementType.SALE_RETURN,
        user_id=None,
        sale_id=sale.id,
    )
    db.commit()
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    kebab = next(row for row in report.meals if row.name == "كباب")
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert kebab.qty_net == Decimal("1.0000")
    assert meat.theoretical_selected == Decimal("0.2500")
    assert meat.sale_returned == Decimal("0.2500")


def test_shared_ingredient_variance_uses_all_sales_not_only_selected(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    salad = ProductCategory(name_ar="سلطات", show_in_pos=True)
    db.add(salad)
    db.flush()
    salad_meal = Product(
        name_ar="سلطة لحم",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("18.000"),
        category_id=salad.id,
        is_active=True,
    )
    db.add(salad_meal)
    db.flush()
    db.add(
        BillOfMaterialsLine(
            parent_product_id=salad_meal.id,
            component_product_id=ids["meat_id"],
            qty_per_parent=Decimal("0.1000"),
        )
    )
    db.commit()
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    _sell(
        db,
        product_id=salad_meal.id,
        qty=Decimal("2"),
        price=Decimal("18.000"),
        deduct={ids["meat_id"]: Decimal("0.2000")},
    )
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert meat.theoretical_selected == Decimal("0.5000")
    assert meat.theoretical_all == Decimal("0.7000")
    assert meat.sale_withdrawn == Decimal("0.7000")
    assert meat.unexplained == Decimal("0.0000")
    assert meat.status == "متسق"


def test_negative_stock_adjustment_flags_count_shortage(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    apply_movement(
        db,
        product_id=ids["meat_id"],
        quantity_delta=Decimal("-0.4000"),
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        note="جرد ناقص",
    )
    db.commit()
    start, end = _period_now()
    report = build_meal_consumption_report(
        db, start, end, category_id=ids["grill_id"]
    )
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert meat.recipe_gap == Decimal("0.0000")
    assert meat.adjustment == Decimal("-0.4000")
    assert meat.remaining == Decimal("9.1000")
    assert meat.status == "تسوية نقص"
    assert report.flagged_count >= 1


def test_admin_page_and_excel_are_read_only(app_db):
    _app, client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("1"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.2500")},
    )
    before = db.execute(select(func.coalesce(func.sum(StockBalance.quantity), 0))).scalar()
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
    resp = client.get(
        f"/reports/meal-consumption?period=month&category_id={ids['grill_id']}"
    )
    assert resp.status_code == 200
    assert "مبيعات الوجبات واستهلاك المخزون" in resp.text
    assert "كباب" in resp.text
    assert "لحم مشوي" in resp.text
    xlsx = client.get(
        f"/reports/export/meal-consumption.xlsx?period=month&category_id={ids['grill_id']}"
    )
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.headers.get("content-type", "")
    db.expire_all()
    after = db.execute(select(func.coalesce(func.sum(StockBalance.quantity), 0))).scalar()
    assert Decimal(str(after)) == Decimal(str(before))


def test_search_limits_sales_to_the_named_meal(app_db):
    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    _sell(
        db,
        product_id=ids["mix_id"],
        qty=Decimal("1"),
        price=Decimal("40.000"),
        deduct={ids["meat_id"]: Decimal("0.4000")},
    )
    start, end = _period_now()
    report = build_meal_consumption_report(db, start, end, q="كباب")
    assert [row.name for row in report.meals] == ["كباب"]
    assert report.meals[0].times_sold == 1
    assert report.meals[0].qty_net == Decimal("2.0000")
    meat = next(row for row in report.ingredients if row.product_id == ids["meat_id"])
    assert meat.theoretical_selected == Decimal("0.5000")


def test_meal_detail_lists_period_sales_and_ingredient_purchases(app_db):
    from modules.reporting.meal_trace import build_meal_trace

    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    sale, _line = _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("2"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.5000")},
    )
    start, end = _period_now()
    trace = build_meal_trace(db, start, end, ids["kebab_id"])
    assert trace.meal_name == "كباب"
    assert trace.times_sold == 1
    assert trace.qty_net == Decimal("2.0000")
    assert len(trace.sales) == 1
    assert trace.sales[0].sale_id == int(sale.id)
    assert trace.sales[0].quantity == Decimal("2.0000")
    meat_buys = [row for row in trace.purchases if row.product_id == ids["meat_id"]]
    assert meat_buys
    assert sum((row.quantity for row in meat_buys), Decimal("0")) == Decimal("10.0000")
    assert any(row.product_id == ids["meat_id"] for row in trace.recipe)


def test_meal_detail_ignores_purchase_outside_period(app_db):
    from modules.inventory.models import StockMovement
    from modules.reporting.meal_trace import build_meal_trace

    _app, _client, db = app_db
    ids = _seed_grill_world(db)
    old = db.scalars(
        select(StockMovement).where(
            StockMovement.product_id == ids["meat_id"],
            StockMovement.movement_type == StockMovementType.PURCHASE,
        )
    ).one()
    old.created_at = _now() - timedelta(days=10)
    db.commit()
    start, end = _period_now()
    trace = build_meal_trace(db, start, end, ids["kebab_id"])
    assert trace.times_sold == 0
    assert trace.purchases == []


def test_admin_can_search_meal_and_open_sale_and_purchase_details(app_db):
    _app, client, db = app_db
    ids = _seed_grill_world(db)
    sale, _line = _sell(
        db,
        product_id=ids["kebab_id"],
        qty=Decimal("1"),
        price=Decimal("25.000"),
        deduct={ids["meat_id"]: Decimal("0.2500")},
    )
    _sell(
        db,
        product_id=ids["mix_id"],
        qty=Decimal("1"),
        price=Decimal("40.000"),
        deduct={ids["meat_id"]: Decimal("0.4000")},
    )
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
    search = client.get("/reports/meal-consumption?period=month&q=كباب")
    assert search.status_code == 200
    assert "كباب" in search.text
    assert "تفاصيل الوجبة" in search.text
    assert f"#{sale.id}" in search.text or f">{sale.id}<" in search.text
    assert "لحم مشوي" in search.text
    detail = client.get(
        f"/reports/meal-consumption?period=month&product_id={ids['kebab_id']}"
    )
    assert detail.status_code == 200
    assert "تفاصيل المبيعات" in detail.text
    assert "تفاصيل مشتريات المكوّنات" in detail.text
    assert str(sale.id) in detail.text

"""تحذير تكرار شراء صنف دون خروج مقابل في فواتير المبيعات."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_purchase_sales_alert_{uuid.uuid4().hex[:8]}.db"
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
    ProductKind,
)
from modules.inventory.models import StockMovementType  # noqa: E402
from modules.inventory.purchase_sales_alert import (  # noqa: E402
    DEFAULT_ALERT_PHONE,
    find_repeat_purchase_gaps,
    resolve_alert_phone,
    save_alert_phone,
    scan_and_notify,
)
from modules.inventory.service import apply_movement, get_main_warehouse  # noqa: E402
from modules.payments.models import (  # noqa: E402
    PaymentMethod,
    PaymentMethodDomain,
    PaymentMethodKind,
    Purchase,
    PurchaseKind,
    PurchaseLine,
)
from modules.sales.models import Sale, SaleLine, SaleStatus  # noqa: E402
from modules.settings.service import set_setting  # noqa: E402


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


def _seed(db):
    method = PaymentMethod(
        name_ar="نقد اختبار",
        kind=PaymentMethodKind.CASH,
        is_active=True,
        business_domain=PaymentMethodDomain.RESTAURANT,
        can_receive=True,
        can_pay=True,
        can_fund=False,
    )
    juice = Product(
        name_ar="عصير معلب",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("8.000"),
        is_active=True,
        direct_purchase_enabled=True,
    )
    meat = Product(
        name_ar="لحم",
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
        is_active=True,
    )
    db.add_all([method, juice, meat, kebab])
    db.flush()
    db.add(
        BillOfMaterialsLine(
            parent_product_id=kebab.id,
            component_product_id=meat.id,
            qty_per_parent=Decimal("0.2500"),
        )
    )
    db.commit()
    return {
        "method_id": int(method.id),
        "juice_id": int(juice.id),
        "meat_id": int(meat.id),
        "kebab_id": int(kebab.id),
        "warehouse_id": int(get_main_warehouse(db).id),
    }


def _buy(db, ids, product_id: int, qty: Decimal) -> None:
    purchase = Purchase(
        payment_method_id=ids["method_id"],
        kind=PurchaseKind.INVENTORY,
        amount=qty,
        warehouse_id=ids["warehouse_id"],
        supplier="مورد اختبار",
    )
    db.add(purchase)
    db.flush()
    db.add(
        PurchaseLine(
            purchase_id=purchase.id,
            product_id=product_id,
            line_kind="PRODUCT",
            quantity=qty,
            unit_cost=Decimal("1.000"),
            line_total=qty,
        )
    )
    apply_movement(
        db,
        product_id=product_id,
        quantity_delta=qty,
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        purchase_id=purchase.id,
        note="شراء اختبار",
    )
    db.commit()


def _sell(db, product_id: int, qty: Decimal, deduct: dict[int, Decimal] | None = None) -> None:
    sale = Sale(status=SaleStatus.COMPLETED, total=qty, created_at=_now())
    db.add(sale)
    db.flush()
    db.add(
        SaleLine(
            sale_id=sale.id,
            product_id=product_id,
            quantity=qty,
            unit_price=Decimal("1.000"),
            line_total=qty,
        )
    )
    if deduct:
        for pid, need in deduct.items():
            apply_movement(
                db,
                product_id=pid,
                quantity_delta=-need,
                movement_type=StockMovementType.SALE,
                user_id=None,
                sale_id=sale.id,
            )
    db.commit()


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


def test_default_alert_phone_is_requested_number(app_db):
    _app, _client, db = app_db
    assert resolve_alert_phone(db) == "0917122552"
    assert DEFAULT_ALERT_PHONE == "0917122552"


def test_repeat_purchase_still_in_stock_is_not_flagged(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["juice_id"], Decimal("10"))
    _buy(db, ids, ids["juice_id"], Decimal("10"))
    gaps = find_repeat_purchase_gaps(db)
    assert gaps == []


def test_single_purchase_missing_from_stock_is_not_flagged(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["juice_id"], Decimal("10"))
    apply_movement(
        db,
        product_id=ids["juice_id"],
        quantity_delta=Decimal("-10"),
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        note="نقص اختبار",
    )
    db.commit()
    assert find_repeat_purchase_gaps(db) == []


def test_repeat_purchase_without_matching_sales_is_flagged(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["juice_id"], Decimal("10"))
    _buy(db, ids, ids["juice_id"], Decimal("6"))
    apply_movement(
        db,
        product_id=ids["juice_id"],
        quantity_delta=Decimal("-16"),
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        note="خروج بلا فاتورة",
    )
    db.commit()
    gaps = find_repeat_purchase_gaps(db)
    assert len(gaps) == 1
    assert gaps[0].product_id == ids["juice_id"]
    assert gaps[0].purchase_count == 2
    assert gaps[0].purchased_qty == Decimal("16.0000")
    assert gaps[0].sold_qty == Decimal("0.0000")
    assert gaps[0].unaccounted_qty == Decimal("16.0000")


def test_repeat_purchase_matched_by_sales_is_not_flagged(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["juice_id"], Decimal("5"))
    _buy(db, ids, ids["juice_id"], Decimal("5"))
    _sell(
        db,
        ids["juice_id"],
        Decimal("10"),
        deduct={ids["juice_id"]: Decimal("10")},
    )
    assert find_repeat_purchase_gaps(db) == []


def test_ingredient_repeat_purchase_flagged_when_recipe_sales_do_not_cover_it(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["meat_id"], Decimal("4"))
    _buy(db, ids, ids["meat_id"], Decimal("4"))
    _sell(
        db,
        ids["kebab_id"],
        Decimal("4"),
        deduct={ids["meat_id"]: Decimal("1")},
    )
    apply_movement(
        db,
        product_id=ids["meat_id"],
        quantity_delta=Decimal("-7"),
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
        note="لحم خرج بلا وصفة",
    )
    db.commit()
    gaps = find_repeat_purchase_gaps(db)
    meat = next(row for row in gaps if row.product_id == ids["meat_id"])
    assert meat.purchase_count == 2
    assert meat.purchased_qty == Decimal("8.0000")
    assert meat.sold_qty == Decimal("1.0000")
    assert meat.unaccounted_qty == Decimal("7.0000")


def test_scan_notifies_configured_phone_once(app_db):
    _app, _client, db = app_db
    ids = _seed(db)
    _buy(db, ids, ids["juice_id"], Decimal("3"))
    _buy(db, ids, ids["juice_id"], Decimal("3"))
    apply_movement(
        db,
        product_id=ids["juice_id"],
        quantity_delta=Decimal("-6"),
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=ids["warehouse_id"],
    )
    db.commit()
    set_setting(db, "messaging_enabled", "1")
    db.commit()
    sent: list[str] = []

    def _fake_send(_db, phone: str, body: str) -> None:
        sent.append(phone)
        assert "عصير معلب" in body

    with patch(
        "modules.inventory.purchase_sales_alert._send_whatsapp",
        side_effect=_fake_send,
    ):
        first = scan_and_notify(db)
        second = scan_and_notify(db)
    assert first == 1
    assert second == 0
    assert sent == ["0917122552"]

    save_alert_phone(db, "0920000000")
    db.commit()
    assert resolve_alert_phone(db) == "0920000000"


def test_admin_page_shows_phone_and_saves_new_number(app_db):
    _app, client, db = app_db
    _login(client)
    page = client.get("/admin/purchase-sales-alerts")
    assert page.status_code == 200
    assert "0917122552" in page.text
    assert "تحذير تكرار الشراء" in page.text
    dash = client.get("/")
    assert dash.status_code == 200
    assert "/admin/purchase-sales-alerts" in dash.text

    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    saved = client.post(
        "/admin/purchase-sales-alerts",
        data={"phone": "0921112233", "csrf_token": token.group(1)},
        follow_redirects=False,
    )
    assert saved.status_code in (302, 303)
    db.expire_all()
    assert resolve_alert_phone(db) == "0921112233"

    bad = client.post(
        "/admin/purchase-sales-alerts",
        data={"phone": "123", "csrf_token": token.group(1)},
        follow_redirects=True,
    )
    assert bad.status_code == 200
    assert "10 أرقام" in bad.text
    db.expire_all()
    assert resolve_alert_phone(db) == "0921112233"

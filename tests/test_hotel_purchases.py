"""فواتير مشتريات الفندق: إدخال للمخزن، تعديل، حذف مع عكس الرصيد."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_purchases_{uuid.uuid4().hex[:8]}.db"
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
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.hotel.purchase_service import (  # noqa: E402
    HotelPurchaseError,
    create_hotel_purchase,
    delete_hotel_purchase,
    edit_hotel_purchase,
    list_hotel_purchases,
)
from modules.hotel.supply_service import (  # noqa: E402
    create_hotel_supply_product,
    ensure_hotel_warehouse,
    issue_hotel_consumption,
)
from modules.inventory.service import get_balance, get_main_warehouse  # noqa: E402
from modules.payments.models import Purchase  # noqa: E402
from modules.payments.service import (  # noqa: E402
    InventoryPurchaseLineIn,
    ensure_supplier_credit_payment_method,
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
def app_db():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield app, client, session
            session.rollback()
    _fresh_db()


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


def _csrf(client: TestClient, path: str = "/admin/hotel/purchases/new") -> str:
    page = client.get(path)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'content="([^"]+)"', page.text)
    assert token, page.text[:500]
    return token.group(1)


def _supply(db, name: str = "مناديل فندق") -> Product:
    return create_hotel_supply_product(db, name_ar=name, unit="علبة")


def _restaurant_stock(db, name: str = "دقيق مطعم") -> Product:
    product = Product(
        name_ar=name,
        kind=ProductKind.STOCK_ONLY,
        unit="كغ",
        is_active=True,
        show_in_pos=False,
        show_in_shop=False,
    )
    db.add(product)
    db.flush()
    return product


def _credit_pm(db):
    return ensure_supplier_credit_payment_method(db)


def test_hotel_purchase_posts_stock_to_hotel_warehouse_only(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "كلور فندق")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    main = get_main_warehouse(db)
    db.commit()

    purchase = create_hotel_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد الفندق",
        note="توريد منظفات",
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("10"),
                unit_cost=Decimal("4.500"),
            )
        ],
        user_id=1,
    )
    db.commit()

    assert purchase.warehouse_id == hotel.id
    assert get_balance(db, product.id, hotel.id) == Decimal("10.0000")
    assert get_balance(db, product.id, main.id) == Decimal("0.0000")
    listed = list_hotel_purchases(db)
    assert any(int(p.id) == int(purchase.id) for p in listed)


def test_hotel_purchase_rejects_restaurant_product(app_db) -> None:
    _app, _client, db = app_db
    flour = _restaurant_stock(db)
    pm = _credit_pm(db)
    db.commit()

    with pytest.raises(HotelPurchaseError):
        create_hotel_purchase(
            db,
            payment_method_id=int(pm.id),
            supplier="مورد",
            note=None,
            lines=[
                InventoryPurchaseLineIn(
                    product_id=flour.id,
                    quantity=Decimal("2"),
                    unit_cost=Decimal("3"),
                )
            ],
            user_id=1,
        )


def test_edit_hotel_purchase_adjusts_hotel_stock(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "شامبو فندق")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    purchase = create_hotel_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("8"),
                unit_cost=Decimal("5"),
            )
        ],
        user_id=1,
    )
    db.commit()

    edit_hotel_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(pm.id),
        supplier="مورد معدّل",
        supplier_phone=None,
        note="تعديل كمية",
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("5"),
                unit_cost=Decimal("5"),
            )
        ],
        user_id=1,
    )
    db.commit()
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("5.0000")
    saved = db.get(Purchase, purchase.id)
    assert saved is not None
    assert saved.supplier == "مورد معدّل"
    assert Decimal(str(saved.amount)) == Decimal("25.000")


def test_delete_hotel_purchase_reverses_hotel_stock(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "صابون فندق")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    purchase = create_hotel_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("6"),
                unit_cost=Decimal("2"),
            )
        ],
        user_id=1,
    )
    db.commit()
    assert get_balance(db, product.id, hotel.id) == Decimal("6.0000")

    delete_hotel_purchase(db, purchase_id=int(purchase.id), user_id=1)
    db.commit()
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("0.0000")
    assert db.get(Purchase, purchase.id) is None


def test_delete_hotel_purchase_blocked_if_stock_consumed(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "معطر مستهلك")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    purchase = create_hotel_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("4"),
                unit_cost=Decimal("3"),
            )
        ],
        user_id=1,
    )
    db.commit()
    issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("3")}],
        note="استهلاك",
        user_id=1,
    )
    db.commit()
    assert get_balance(db, product.id, hotel.id) == Decimal("1.0000")

    with pytest.raises(Exception):
        delete_hotel_purchase(db, purchase_id=int(purchase.id), user_id=1)
        db.commit()
    db.rollback()
    db.expire_all()
    assert db.get(Purchase, purchase.id) is not None
    assert get_balance(db, product.id, hotel.id) == Decimal("1.0000")


def test_hotel_purchase_pages_create_edit_delete(app_db) -> None:
    _app, client, db = app_db
    product = _supply(db, "مناديل صفحة")
    flour = _restaurant_stock(db, "أرز مطعم صفحة")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    db.commit()
    _login(client)

    supplies = client.get("/admin/hotel/supplies")
    assert supplies.status_code == 200
    assert "/admin/hotel/purchases" in supplies.text

    listing = client.get("/admin/hotel/purchases")
    assert listing.status_code == 200
    assert "فواتير مشتريات الفندق" in listing.text

    form = client.get("/admin/hotel/purchases/new")
    assert form.status_code == 200
    assert "مناديل صفحة" in form.text
    assert "أرز مطعم صفحة" not in form.text
    assert "مخزن الفندق" in form.text

    token = _csrf(client)
    created = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(pm.id),
            "supplier": "مورد الصفحة",
            "product_id": str(product.id),
            "quantity": "7",
            "unit_cost": "3.000",
            "note": "فاتورة صفحة",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303), created.text[:400]
    db.expire_all()
    purchase = (
        db.query(Purchase)
        .filter(Purchase.supplier == "مورد الصفحة")
        .order_by(Purchase.id.desc())
        .first()
    )
    assert purchase is not None
    purchase_id = int(purchase.id)
    assert purchase.warehouse_id == hotel.id
    assert get_balance(db, product.id, hotel.id) == Decimal("7.0000")

    detail = client.get(f"/admin/hotel/purchases/{purchase_id}")
    assert detail.status_code == 200
    assert "مورد الصفحة" in detail.text
    assert "تعديل" in detail.text

    edit_page = client.get(f"/admin/hotel/purchases/{purchase_id}/edit")
    assert edit_page.status_code == 200
    token = _csrf(client, f"/admin/hotel/purchases/{purchase_id}/edit")
    edited = client.post(
        f"/admin/hotel/purchases/{purchase_id}/edit",
        data={
            "csrf_token": token,
            "payment_method_id": str(pm.id),
            "supplier": "مورد الصفحة",
            "product_id": str(product.id),
            "quantity": "3",
            "unit_cost": "3.000",
        },
        follow_redirects=False,
    )
    assert edited.status_code in (302, 303), edited.text[:400]
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("3.0000")

    token = _csrf(client, f"/admin/hotel/purchases/{purchase_id}")
    deleted = client.post(
        f"/admin/hotel/purchases/{purchase_id}/delete",
        data={"csrf_token": token, "stock_action": "reverse"},
        follow_redirects=False,
    )
    assert deleted.status_code in (302, 303)
    db.expire_all()
    assert db.get(Purchase, purchase_id) is None
    assert get_balance(db, product.id, hotel.id) == Decimal("0.0000")
    assert flour.id  # صنف المطعم بقي خارج فاتورة الفندق


def test_hotel_purchase_edit_page_deletes_invoice_and_last_line(app_db) -> None:
    """صفحة التعديل تحذف الفاتورة، و× على آخر بند لا يبقى بلا أثر."""
    _app, client, db = app_db
    product = _supply(db, "صابون تعديل")
    pm = _credit_pm(db)
    hotel = ensure_hotel_warehouse(db)
    db.commit()
    _login(client)

    token = _csrf(client)
    created = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(pm.id),
            "supplier": "مورد التعديل",
            "product_id": str(product.id),
            "quantity": "5",
            "unit_cost": "4.000",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303), created.text[:400]
    db.expire_all()
    purchase = (
        db.query(Purchase)
        .filter(Purchase.supplier == "مورد التعديل")
        .order_by(Purchase.id.desc())
        .first()
    )
    assert purchase is not None
    purchase_id = int(purchase.id)
    assert get_balance(db, product.id, hotel.id) == Decimal("5.0000")

    edit_page = client.get(f"/admin/hotel/purchases/{purchase_id}/edit")
    assert edit_page.status_code == 200
    assert f'action="/admin/hotel/purchases/{purchase_id}/delete"' in edit_page.text
    assert "حذف الفاتورة" in edit_page.text
    assert 'length <= 1) return;' not in edit_page.text
    assert "hotel-purchase-delete-form" in edit_page.text

    token = _csrf(client, f"/admin/hotel/purchases/{purchase_id}/edit")
    deleted = client.post(
        f"/admin/hotel/purchases/{purchase_id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert deleted.status_code in (302, 303), deleted.text[:400]
    db.expire_all()
    assert db.get(Purchase, purchase_id) is None
    assert get_balance(db, product.id, hotel.id) == Decimal("0.0000")

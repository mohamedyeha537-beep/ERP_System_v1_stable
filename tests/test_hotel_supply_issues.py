"""أذونات صرف مستلزمات الفندق: مستند مثل فاتورة الشراء يخصم المخزون بدل إدخاله."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_supply_issues_{uuid.uuid4().hex[:8]}.db"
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
from modules.hotel.supply_models import HotelSupplyIssue  # noqa: E402
from modules.hotel.supply_service import (  # noqa: E402
    HotelSupplyError,
    create_hotel_supply_product,
    delete_hotel_supply_issue,
    edit_hotel_supply_issue,
    ensure_hotel_warehouse,
    issue_hotel_consumption,
)
from modules.hotel.purchase_service import create_hotel_purchase  # noqa: E402
from modules.inventory.models import InventoryLot, StockMovement, StockMovementType  # noqa: E402
from modules.inventory.service import apply_movement, get_balance  # noqa: E402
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


def _csrf(client: TestClient, path: str = "/admin/hotel/issues/new") -> str:
    page = client.get(path)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'content="([^"]+)"', page.text)
    assert token, page.text[:500]
    return token.group(1)


def _supply(db, name: str = "مناديل صرف") -> Product:
    return create_hotel_supply_product(db, name_ar=name, unit="علبة")


def _restaurant_stock(db, name: str = "دقيق مطعم صرف") -> Product:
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


def _stock(db, product: Product, qty: Decimal) -> None:
    hotel = ensure_hotel_warehouse(db)
    apply_movement(
        db,
        product_id=product.id,
        quantity_delta=qty,
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=hotel.id,
    )


def test_issue_voucher_deducts_hotel_stock_like_purchase_reverse(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "كلور صرف")
    _stock(db, product, Decimal("10"))
    hotel = ensure_hotel_warehouse(db)
    issue = issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("3")}],
        note="تنظيف الطابق",
        issued_to="التدبير الفندقي",
        user_id=1,
    )
    db.commit()
    db.expire_all()
    assert issue.id
    assert issue.issued_to == "التدبير الفندقي"
    assert get_balance(db, product.id, hotel.id) == Decimal("7.0000")
    mv = (
        db.query(StockMovement)
        .filter_by(product_id=product.id, movement_type=StockMovementType.CONSUMPTION)
        .one()
    )
    assert mv.warehouse_id == hotel.id
    assert Decimal(str(mv.quantity)) == Decimal("-3.0000")
    assert db.query(Purchase).count() == 0


def test_issue_voucher_rejects_restaurant_product_and_short_stock(app_db) -> None:
    _app, _client, db = app_db
    hotel_item = _supply(db, "صابون صرف")
    flour = _restaurant_stock(db)
    _stock(db, hotel_item, Decimal("2"))
    hotel = ensure_hotel_warehouse(db)
    db.commit()

    with pytest.raises(HotelSupplyError):
        issue_hotel_consumption(
            db,
            lines=[{"product_id": flour.id, "quantity": Decimal("1")}],
            note="خطأ",
            user_id=1,
        )
    db.rollback()
    with pytest.raises(HotelSupplyError):
        issue_hotel_consumption(
            db,
            lines=[{"product_id": hotel_item.id, "quantity": Decimal("5")}],
            note="نقص",
            user_id=1,
        )
    db.rollback()
    db.expire_all()
    assert get_balance(db, hotel_item.id, hotel.id) == Decimal("2.0000")
    assert (
        db.query(HotelSupplyIssue)
        .filter(HotelSupplyIssue.note.in_(["خطأ", "نقص"]))
        .count()
        == 0
    )


def test_edit_and_delete_issue_voucher_reverse_stock(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "معطر صرف")
    _stock(db, product, Decimal("10"))
    hotel = ensure_hotel_warehouse(db)
    issue = issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("4")}],
        note="صرف أول",
        issued_to="المغسلة",
        user_id=1,
    )
    db.commit()
    assert get_balance(db, product.id, hotel.id) == Decimal("6.0000")

    edit_hotel_supply_issue(
        db,
        issue_id=int(issue.id),
        lines=[{"product_id": product.id, "quantity": Decimal("2")}],
        note="صرف معدّل",
        issued_to="الشقق",
        user_id=1,
    )
    db.commit()
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("8.0000")
    saved = db.get(HotelSupplyIssue, issue.id)
    assert saved is not None
    assert saved.note == "صرف معدّل"
    assert saved.issued_to == "الشقق"
    assert Decimal(str(saved.lines[0].quantity)) == Decimal("2.0000")

    delete_hotel_supply_issue(db, issue_id=int(issue.id), user_id=1)
    db.commit()
    db.expire_all()
    assert db.get(HotelSupplyIssue, issue.id) is None
    assert get_balance(db, product.id, hotel.id) == Decimal("10.0000")


def test_edit_issue_voucher_blocked_when_stock_short(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "مناديل نقص تعديل")
    _stock(db, product, Decimal("5"))
    hotel = ensure_hotel_warehouse(db)
    issue = issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("2")}],
        note="صرف",
        user_id=1,
    )
    db.commit()
    with pytest.raises(HotelSupplyError):
        edit_hotel_supply_issue(
            db,
            issue_id=int(issue.id),
            lines=[{"product_id": product.id, "quantity": Decimal("9")}],
            note="زيادة",
            user_id=1,
        )
    db.rollback()
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("3.0000")
    saved = db.get(HotelSupplyIssue, issue.id)
    assert saved is not None
    assert Decimal(str(saved.lines[0].quantity)) == Decimal("2.0000")


def test_delete_issue_voucher_restores_fifo_lot_remaining(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "كلور دفعة صرف")
    pm = ensure_supplier_credit_payment_method(db)
    hotel = ensure_hotel_warehouse(db)
    create_hotel_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[
            InventoryPurchaseLineIn(
                product_id=product.id,
                quantity=Decimal("10"),
                unit_cost=Decimal("2"),
            )
        ],
        user_id=1,
    )
    db.commit()
    lot = db.query(InventoryLot).filter_by(product_id=product.id).one()
    assert Decimal(str(lot.qty_remaining)) == Decimal("10.0000")

    issue = issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("3")}],
        note="صرف دفعة",
        user_id=1,
    )
    db.commit()
    db.expire_all()
    lot = db.query(InventoryLot).filter_by(product_id=product.id).one()
    assert get_balance(db, product.id, hotel.id) == Decimal("7.0000")
    assert Decimal(str(lot.qty_remaining)) == Decimal("7.0000")

    delete_hotel_supply_issue(db, issue_id=int(issue.id), user_id=1)
    db.commit()
    db.expire_all()
    lot = db.query(InventoryLot).filter_by(product_id=product.id).one()
    assert get_balance(db, product.id, hotel.id) == Decimal("10.0000")
    assert Decimal(str(lot.qty_remaining)) == Decimal("10.0000")


def test_issue_voucher_pages_create_edit_delete(app_db) -> None:
    _app, client, db = app_db
    product = _supply(db, "مناديل صفحة صرف")
    flour = _restaurant_stock(db, "أرز مطعم صفحة صرف")
    _stock(db, product, Decimal("8"))
    hotel = ensure_hotel_warehouse(db)
    db.commit()
    _login(client)

    supplies = client.get("/admin/hotel/supplies")
    assert supplies.status_code == 200
    assert "/admin/hotel/issues/new" in supplies.text
    assert "إذن صرف" in supplies.text
    assert 'action="/admin/hotel/supplies/issue"' not in supplies.text

    listing = client.get("/admin/hotel/issues")
    assert listing.status_code == 200
    assert "أذونات صرف الفندق" in listing.text

    form = client.get("/admin/hotel/issues/new")
    assert form.status_code == 200
    assert "مناديل صفحة صرف" in form.text
    assert "أرز مطعم صفحة صرف" not in form.text
    assert "مخزن الفندق" in form.text
    assert "طريقة السداد" not in form.text
    assert "المورّد" not in form.text
    assert "إضافة بند" in form.text

    token = _csrf(client)
    created = client.post(
        "/admin/hotel/issues/new",
        data={
            "csrf_token": token,
            "issued_to": "التدبير",
            "note": "صرف شقق",
            "product_id": str(product.id),
            "quantity": "3",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303)
    db.expire_all()
    issue = db.query(HotelSupplyIssue).filter_by(note="صرف شقق").one()
    issue_id = int(issue.id)
    assert get_balance(db, product.id, hotel.id) == Decimal("5.0000")

    detail = client.get(f"/admin/hotel/issues/{issue_id}")
    assert detail.status_code == 200
    assert "إذن صرف" in detail.text
    assert "مناديل صفحة صرف" in detail.text
    assert "التدبير" in detail.text

    edit_page = client.get(f"/admin/hotel/issues/{issue_id}/edit")
    assert edit_page.status_code == 200
    token = _csrf(client, f"/admin/hotel/issues/{issue_id}/edit")
    edited = client.post(
        f"/admin/hotel/issues/{issue_id}/edit",
        data={
            "csrf_token": token,
            "issued_to": "المغسلة",
            "note": "تعديل صرف",
            "product_id": str(product.id),
            "quantity": "1",
        },
        follow_redirects=False,
    )
    assert edited.status_code in (302, 303)
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("7.0000")

    token = _csrf(client, f"/admin/hotel/issues/{issue_id}")
    deleted = client.post(
        f"/admin/hotel/issues/{issue_id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert deleted.status_code in (302, 303)
    db.expire_all()
    assert db.get(HotelSupplyIssue, issue_id) is None
    assert get_balance(db, product.id, hotel.id) == Decimal("8.0000")
    assert flour.id

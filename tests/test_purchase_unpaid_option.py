"""خيار غير مدفوع عند إدخال فواتير الشراء حتى تُحتسب ديون الموردين."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_purchase_unpaid_option_{uuid.uuid4().hex[:8]}.db"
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
from modules.authz.models import Role, User  # noqa: E402
from modules.authz.permissions import CATALOG_PURCHASES_ROLE_NAME_AR  # noqa: E402
from modules.authz.service import hash_password  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.hotel.supply_service import (  # noqa: E402
    create_hotel_supply_product,
    ensure_hotel_warehouse,
)
from modules.inventory.service import get_balance, get_main_warehouse  # noqa: E402
from modules.payments.models import PaymentMethodDomain, Purchase  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_purchase_custody_payment_method,
    ensure_supplier_credit_payment_method,
    purchase_outstanding,
    sum_purchase_payments,
)
from modules.payments.shift_handoff_service import (  # noqa: E402
    ensure_main_treasury_payment_method,
)
from modules.payments.models import PaymentMethodKind  # noqa: E402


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


def _csrf(client: TestClient, path: str) -> str:
    page = client.get(path)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
    assert token, page.text[:500]
    return token.group(1)


def _login(client: TestClient, username: str, password: str) -> None:
    token = _csrf(client, "/auth/login")
    login = client.post(
        "/auth/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=False,
    )
    assert login.status_code in (302, 303), login.text[:400]


def _ensure_clerk(db, *, username: str, view_scope: str) -> User:
    role = db.query(Role).filter(Role.name_ar == CATALOG_PURCHASES_ROLE_NAME_AR).one()
    user = db.query(User).filter(User.username == username).one_or_none()
    if user is None:
        user = User(
            username=username,
            password_hash=hash_password("BuyUnpaid2026"),
            is_active=True,
            view_scope=view_scope,
            roles=[role],
        )
        db.add(user)
    else:
        user.password_hash = hash_password("BuyUnpaid2026")
        user.view_scope = view_scope
        user.roles = [role]
        user.is_active = True
    db.commit()
    db.refresh(user)
    return user


def _restaurant_stock(db, name: str = "دقيق غير مدفوع") -> Product:
    cat = ProductCategory(name_ar=f"م-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    product = Product(
        name_ar=name,
        category_id=int(cat.id),
        unit="كغ",
        kind=ProductKind.STOCK_ONLY,
        sell_price=Decimal("0"),
        is_active=True,
        show_in_pos=False,
        show_in_shop=False,
    )
    db.add(product)
    db.flush()
    return product


def test_hotel_clerk_new_purchase_form_shows_unpaid_option(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="hotel_purchases", view_scope="hotel")
    create_hotel_supply_product(db, name_ar="مناديل غير مدفوعة", unit="علبة")
    db.commit()
    _login(client, "hotel_purchases", "BuyUnpaid2026")

    form = client.get("/admin/hotel/purchases/new")
    assert form.status_code == 200
    assert ">غير مدفوع<" in form.text
    credit = ensure_supplier_credit_payment_method(db)
    assert f'value="{credit.id}"' in form.text
    cash = ensure_purchase_custody_payment_method(db, domain=PaymentMethodDomain.HOTEL)
    assert f'value="{cash.id}"' in form.text


def test_hotel_clerk_unpaid_purchase_creates_supplier_debt(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="hotel_purchases", view_scope="hotel")
    product = create_hotel_supply_product(db, name_ar="كلور دين", unit="قطعة")
    hotel = ensure_hotel_warehouse(db)
    credit = ensure_supplier_credit_payment_method(db)
    db.commit()
    _login(client, "hotel_purchases", "BuyUnpaid2026")

    token = _csrf(client, "/admin/hotel/purchases/new")
    created = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(credit.id),
            "supplier": "مورد آجل فندق",
            "product_id": str(product.id),
            "quantity": "4",
            "unit_cost": "12.500",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303), created.text[:400]
    assert "error=" not in (created.headers.get("location") or "")

    db.expire_all()
    purchase = (
        db.query(Purchase)
        .filter(Purchase.supplier == "مورد آجل فندق")
        .order_by(Purchase.id.desc())
        .first()
    )
    assert purchase is not None
    assert int(purchase.payment_method_id) == int(credit.id)
    assert Decimal(str(purchase.amount)) == Decimal("50.000")
    assert sum_purchase_payments(db, purchase.id) == Decimal("0")
    assert purchase_outstanding(db, purchase) == Decimal("50.000")
    assert get_balance(db, product.id, hotel.id) == Decimal("4.0000")

    listing = client.get("/admin/hotel/purchases")
    assert listing.status_code == 200
    assert "مورد آجل فندق" in listing.text
    assert "المتبقي للموردين" in listing.text


def test_hotel_clerk_cash_purchase_stays_paid(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="hotel_purchases", view_scope="hotel")
    product = create_hotel_supply_product(db, name_ar="صابون مدفوع", unit="قطعة")
    hotel = ensure_hotel_warehouse(db)
    cash = ensure_purchase_custody_payment_method(db, domain=PaymentMethodDomain.HOTEL)
    db.commit()
    _login(client, "hotel_purchases", "BuyUnpaid2026")

    token = _csrf(client, "/admin/hotel/purchases/new")
    created = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(cash.id),
            "supplier": "مورد نقدي فندق",
            "product_id": str(product.id),
            "quantity": "2",
            "unit_cost": "5.000",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303), created.text[:400]
    db.expire_all()
    purchase = (
        db.query(Purchase)
        .filter(Purchase.supplier == "مورد نقدي فندق")
        .order_by(Purchase.id.desc())
        .first()
    )
    assert purchase is not None
    assert sum_purchase_payments(db, purchase.id) == Decimal("10.000")
    assert purchase_outstanding(db, purchase) == Decimal("0")
    assert get_balance(db, product.id, hotel.id) == Decimal("2.0000")


def test_hotel_clerk_cannot_pay_unpaid_from_main_treasury(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="hotel_purchases", view_scope="hotel")
    product = create_hotel_supply_product(db, name_ar="مسحوق خزينة", unit="كيس")
    credit = ensure_supplier_credit_payment_method(db)
    treasury = ensure_main_treasury_payment_method(db, PaymentMethodKind.CASH)
    db.commit()
    _login(client, "hotel_purchases", "BuyUnpaid2026")

    token = _csrf(client, "/admin/hotel/purchases/new")
    created = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(treasury.id),
            "supplier": "مورد خزينة مرفوض",
            "product_id": str(product.id),
            "quantity": "1",
            "unit_cost": "3.000",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303)
    assert "error=" in (created.headers.get("location") or "")
    db.expire_all()
    assert (
        db.query(Purchase).filter(Purchase.supplier == "مورد خزينة مرفوض").first()
        is None
    )

    token = _csrf(client, "/admin/hotel/purchases/new")
    unpaid = client.post(
        "/admin/hotel/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(credit.id),
            "supplier": "مورد جزئي فندق",
            "product_id": str(product.id),
            "quantity": "2",
            "unit_cost": "10.000",
            "pay_now_method_id": str(treasury.id),
            "pay_now_amount": "5.000",
        },
        follow_redirects=False,
    )
    assert unpaid.status_code in (302, 303)
    assert "error=" in (unpaid.headers.get("location") or "")


def test_restaurant_clerk_new_purchase_form_shows_unpaid_option(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="purchases", view_scope="restaurant")
    _restaurant_stock(db)
    db.commit()
    _login(client, "purchases", "BuyUnpaid2026")

    form = client.get("/admin/purchases/new")
    assert form.status_code == 200
    credit = ensure_supplier_credit_payment_method(db)
    assert f'value="{credit.id}"' in form.text
    assert 'data-credit="1"' in form.text
    assert ">غير مدفوع<" in form.text


def test_restaurant_clerk_unpaid_purchase_creates_supplier_debt(app_db) -> None:
    _app, client, db = app_db
    _ensure_clerk(db, username="purchases", view_scope="restaurant")
    product = _restaurant_stock(db, "سكر آجل")
    warehouse = get_main_warehouse(db)
    credit = ensure_supplier_credit_payment_method(db)
    db.commit()
    _login(client, "purchases", "BuyUnpaid2026")

    token = _csrf(client, "/admin/purchases/new")
    created = client.post(
        "/admin/purchases/new",
        data={
            "csrf_token": token,
            "payment_method_id": str(credit.id),
            "warehouse_id": str(warehouse.id),
            "supplier": "مورد آجل مطعم",
            "product_id": str(product.id),
            "quantity": "3",
            "unit_cost": "7.000",
            "line_kind": "PRODUCT",
        },
        follow_redirects=False,
    )
    assert created.status_code in (302, 303), created.text[:400]
    location = created.headers.get("location") or ""
    assert "error=" not in location, location

    db.expire_all()
    purchase = (
        db.query(Purchase)
        .filter(Purchase.supplier == "مورد آجل مطعم")
        .order_by(Purchase.id.desc())
        .first()
    )
    assert purchase is not None
    assert int(purchase.payment_method_id) == int(credit.id)
    assert sum_purchase_payments(db, purchase.id) == Decimal("0")
    assert purchase_outstanding(db, purchase) == Decimal("21.000")
    assert get_balance(db, product.id, warehouse.id) == Decimal("3.0000")

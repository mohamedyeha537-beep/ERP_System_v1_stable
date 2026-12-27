"""موظف مشتريات الفندق: دخول بلا PIN استقبال، وهبوط على فواتير مشتريات الفندق."""
from __future__ import annotations

import os
import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_purchases_clerk_{uuid.uuid4().hex[:8]}.db"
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
from modules.authz.domain_scope import (  # noqa: E402
    default_landing_path,
    domain_scope_redirect_path,
)
from modules.authz.kiosk import requires_hotel_shift_pin  # noqa: E402
from modules.authz.models import Role, User  # noqa: E402
from modules.authz.permissions import CATALOG_PURCHASES_ROLE_NAME_AR  # noqa: E402
from modules.authz.service import hash_password  # noqa: E402
from modules.catalog.models import Product, ProductKind, ProductUnit  # noqa: E402
from modules.catalog.service import ensure_default_units  # noqa: E402
from modules.hotel.supply_service import create_hotel_supply_product  # noqa: E402
from modules.platform.business_domain import HOTEL_STAFF_ROLE_NAME_AR  # noqa: E402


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


def _role(name: str, codes: set[str]):
    perms = [SimpleNamespace(code=c) for c in codes]
    return SimpleNamespace(name_ar=name, permissions=perms)


def _user(*, roles: list, view_scope: str = "hotel"):
    return SimpleNamespace(
        username="clerk",
        view_scope=view_scope,
        roles=roles,
        permission_grants=[],
        permission_denies=[],
    )


def _csrf(client: TestClient) -> str:
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, page.text[:400]
    return token.group(1)


def _ensure_hotel_purchases_user(db) -> User:
    role = db.query(Role).filter(Role.name_ar == CATALOG_PURCHASES_ROLE_NAME_AR).one()
    user = db.query(User).filter(User.username == "hotel_purchases").one_or_none()
    if user is None:
        user = User(
            username="hotel_purchases",
            password_hash=hash_password("HotelBuy2026"),
            is_active=True,
            view_scope="hotel",
            roles=[role],
        )
        db.add(user)
    else:
        user.password_hash = hash_password("HotelBuy2026")
        user.view_scope = "hotel"
        user.roles = [role]
        user.is_active = True
    db.commit()
    db.refresh(user)
    return user


def test_hotel_purchases_clerk_does_not_require_reception_pin():
    clerk = _user(
        roles=[_role(CATALOG_PURCHASES_ROLE_NAME_AR, {"catalog:write", "purchases:invoices"})]
    )
    staff = _user(
        roles=[
            _role(
                HOTEL_STAFF_ROLE_NAME_AR,
                {"hotel:booking:view", "hotel:booking:create", "hotel:booking:checkin"},
            )
        ]
    )
    assert requires_hotel_shift_pin(clerk) is False
    assert requires_hotel_shift_pin(staff) is True


def test_hotel_purchases_clerk_lands_on_hotel_purchases():
    clerk = _user(
        roles=[_role(CATALOG_PURCHASES_ROLE_NAME_AR, {"catalog:write", "purchases:invoices"})]
    )
    staff = _user(
        roles=[_role(HOTEL_STAFF_ROLE_NAME_AR, {"hotel:booking:view"})]
    )
    assert default_landing_path(clerk) == "/admin/hotel/purchases"
    assert domain_scope_redirect_path(clerk, "/") == "/admin/hotel/purchases"
    assert domain_scope_redirect_path(clerk, "/pos") == "/admin/hotel/purchases"
    assert domain_scope_redirect_path(clerk, "/admin/hotel/purchases") is None
    assert default_landing_path(staff) == "/admin/hotel/dashboard"


def test_hotel_purchases_clerk_login_opens_purchase_pages(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    login = client.post(
        "/auth/login",
        data={
            "username": "hotel_purchases",
            "password": "HotelBuy2026",
            "csrf_token": _csrf(client),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)
    assert login.headers.get("location") == "/admin/hotel/purchases"

    listing = client.get("/admin/hotel/purchases")
    assert listing.status_code == 200
    assert "فواتير مشتريات الفندق" in listing.text

    form = client.get("/admin/hotel/purchases/new")
    assert form.status_code == 200
    assert "فاتورة شراء فندق جديدة" in form.text

    home = client.get("/", follow_redirects=False)
    assert home.status_code in (302, 303)
    assert home.headers.get("location") == "/admin/hotel/purchases"

    pin = client.get("/admin/hotel/pin", follow_redirects=False)
    assert pin.status_code in (302, 303, 403)
    if pin.status_code in (302, 303):
        assert pin.headers.get("location") != "/admin/hotel/pin"


def _login_hotel_purchases(client: TestClient) -> None:
    login = client.post(
        "/auth/login",
        data={
            "username": "hotel_purchases",
            "password": "HotelBuy2026",
            "csrf_token": _csrf(client),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)


def _page_csrf(client: TestClient, path: str) -> str:
    page = client.get(path)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token is None:
        token = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
    assert token, page.text[:400]
    return token.group(1)


def test_hotel_purchases_clerk_can_open_catalog_and_units():
    clerk = _user(
        roles=[_role(CATALOG_PURCHASES_ROLE_NAME_AR, {"catalog:write", "purchases:invoices"})]
    )
    staff = _user(
        roles=[_role(HOTEL_STAFF_ROLE_NAME_AR, {"hotel:booking:view"})]
    )
    assert domain_scope_redirect_path(clerk, "/catalog/products") is None
    assert domain_scope_redirect_path(clerk, "/catalog/products/new") is None
    assert domain_scope_redirect_path(clerk, "/catalog/units") is None
    assert domain_scope_redirect_path(staff, "/catalog/products") == "/admin/hotel/dashboard"
    assert domain_scope_redirect_path(staff, "/catalog/units") == "/admin/hotel/dashboard"


def test_hotel_purchases_clerk_manages_hotel_items_and_units(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(db, name_ar="صابون كتالوج فندق", unit="قطعة")
    meal = Product(
        name_ar="وجبة مطعم لا تظهر للفندق",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=10,
        is_active=True,
        show_in_pos=True,
        show_in_shop=True,
    )
    db.add(meal)
    db.commit()
    meal_id = int(meal.id)
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)

    listing = client.get("/admin/hotel/purchases")
    assert listing.status_code == 200
    assert "/catalog/products" in listing.text
    assert "/catalog/units" in listing.text

    products = client.get("/catalog/products", follow_redirects=False)
    assert products.status_code == 200, products.headers.get("location")
    assert "صابون كتالوج فندق" in products.text
    assert "وجبة مطعم لا تظهر للفندق" not in products.text

    blocked = client.get(f"/catalog/products/{meal_id}/edit", follow_redirects=False)
    assert blocked.status_code in (302, 303, 403)
    if blocked.status_code in (302, 303):
        assert "/catalog/products" in (blocked.headers.get("location") or "")

    edit = client.get(f"/catalog/products/{hotel_item_id}/edit", follow_redirects=False)
    assert edit.status_code == 200
    assert "صابون كتالوج فندق" in edit.text

    units = client.get("/catalog/units", follow_redirects=False)
    assert units.status_code == 200, units.headers.get("location")
    assert "وحدات القياس" in units.text

    token = _page_csrf(client, "/catalog/units")
    added = client.post(
        "/catalog/units/add",
        data={"csrf_token": token, "name_ar": "عبوة فندق", "sort_order": "90"},
        follow_redirects=False,
    )
    assert added.status_code in (302, 303), added.text[:400]
    db.expire_all()
    unit = db.query(ProductUnit).filter(ProductUnit.name_ar == "عبوة فندق").one()

    token = _page_csrf(client, "/catalog/units")
    renamed = client.post(
        f"/catalog/units/{unit.id}/edit",
        data={
            "csrf_token": token,
            "name_ar": "عبوة فندق معدلة",
            "sort_order": "91",
        },
        follow_redirects=False,
    )
    assert renamed.status_code in (302, 303), renamed.text[:400]
    db.expire_all()
    saved = db.get(ProductUnit, unit.id)
    assert saved is not None
    assert saved.name_ar == "عبوة فندق معدلة"
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None

    token = _page_csrf(client, f"/catalog/products/{hotel_item_id}/edit")
    updated = client.post(
        f"/catalog/products/{hotel_item_id}/edit",
        data={
            "csrf_token": token,
            "name_ar": "صابون كتالوج فندق",
            "unit": "عبوة فندق معدلة",
            "kind": "STOCK_ONLY",
            "reorder_level": "0",
        },
        follow_redirects=False,
    )
    assert updated.status_code in (302, 303), updated.text[:400]
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "عبوة فندق معدلة"


def test_hotel_purchases_clerk_can_edit_supply_unit_from_warehouse(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(
        db, name_ar="صابون سائل يدين", unit="قطعة"
    )
    hotel_item.unit = "18"
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)

    page = client.get("/admin/hotel/supplies", follow_redirects=False)
    assert page.status_code == 200, page.headers.get("location")
    assert "صابون سائل يدين" in page.text
    assert "حفظ التعديل" in page.text
    assert f"/admin/hotel/supplies/products/{hotel_item_id}/edit" in page.text
    assert "/catalog/units" in page.text

    token = _page_csrf(client, "/admin/hotel/supplies")
    saved = client.post(
        f"/admin/hotel/supplies/products/{hotel_item_id}/edit",
        data={
            "csrf_token": token,
            "name_ar": "صابون سائل يدين",
            "unit": "لتر",
        },
        follow_redirects=False,
    )
    assert saved.status_code in (302, 303), saved.text[:400]
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "لتر"

    listing = client.get("/admin/hotel/supplies")
    assert listing.status_code == 200
    assert ">لتر<" in listing.text or "لتر" in listing.text
    assert ">18<" not in listing.text


def test_hotel_purchases_clerk_cannot_save_numeric_supply_unit(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(db, name_ar="كلور مخزن", unit="قطعة")
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)
    token = _page_csrf(client, "/admin/hotel/supplies")
    rejected = client.post(
        f"/admin/hotel/supplies/products/{hotel_item_id}/edit",
        data={
            "csrf_token": token,
            "name_ar": "كلور مخزن",
            "unit": "18",
        },
        follow_redirects=False,
    )
    assert rejected.status_code in (302, 303, 400)
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "قطعة"

    token = _page_csrf(client, "/admin/hotel/supplies")
    created = client.post(
        "/admin/hotel/supplies/products",
        data={"csrf_token": token, "name_ar": "صابون رقمي", "unit": "18"},
        follow_redirects=False,
    )
    assert created.status_code in (302, 303, 400)
    db.expire_all()
    assert (
        db.query(Product).filter(Product.name_ar == "صابون رقمي").one_or_none() is None
    )


def test_warehouse_does_not_offer_numeric_unit_as_a_choice(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(
        db, name_ar="صابون سائل يدين", unit="قطعة"
    )
    hotel_item.unit = "18"
    db.commit()

    _login_hotel_purchases(client)
    page = client.get("/admin/hotel/supplies", follow_redirects=False)
    assert page.status_code == 200, page.headers.get("location")
    assert "صابون سائل يدين" in page.text
    assert 'value="18"' not in page.text
    assert ">18<" not in page.text
    assert "اختر الوحدة" in page.text
    assert "قطعة" in page.text


def test_catalog_product_form_does_not_offer_numeric_unit(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(
        db, name_ar="صابون كتالوج رقم", unit="قطعة"
    )
    hotel_item.unit = "18"
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)
    edit = client.get(f"/catalog/products/{hotel_item_id}/edit", follow_redirects=False)
    assert edit.status_code == 200, edit.headers.get("location")
    assert 'value="18"' not in edit.text
    assert "18 (قديمة)" not in edit.text
    assert "اختر الوحدة" in edit.text


def test_units_page_lets_clerk_replace_invalid_product_unit(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(
        db, name_ar="صابون وحدات فندق", unit="قطعة"
    )
    hotel_item.unit = "18"
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)
    units = client.get("/catalog/units", follow_redirects=False)
    assert units.status_code == 200, units.headers.get("location")
    assert "صابون وحدات فندق" in units.text
    assert "18" in units.text
    assert "/catalog/units/products/" in units.text
    assert "/admin/hotel/supplies" in units.text

    token = _page_csrf(client, "/catalog/units")
    saved = client.post(
        f"/catalog/units/products/{hotel_item_id}/unit",
        data={"csrf_token": token, "unit": "قطعة"},
        follow_redirects=False,
    )
    assert saved.status_code in (302, 303), saved.text[:400]
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "قطعة"

    units_after = client.get("/catalog/units")
    assert units_after.status_code == 200
    assert "صابون وحدات فندق" not in units_after.text


def test_hotel_clerk_cannot_repair_restaurant_product_unit(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    meal = Product(
        name_ar="وجبة وحدة مطعم",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=10,
        is_active=True,
        show_in_pos=True,
        show_in_shop=True,
    )
    db.add(meal)
    db.commit()
    meal_id = int(meal.id)

    _login_hotel_purchases(client)
    token = _page_csrf(client, "/catalog/units")
    blocked = client.post(
        f"/catalog/units/products/{meal_id}/unit",
        data={"csrf_token": token, "unit": "لتر"},
        follow_redirects=False,
    )
    assert blocked.status_code in (302, 303, 403)
    db.expire_all()
    meal = db.get(Product, meal_id)
    assert meal is not None
    assert meal.unit == "قطعة"


def test_hotel_clerk_cannot_save_numeric_unit_from_units_page(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(
        db, name_ar="صابون رفض رقم", unit="قطعة"
    )
    hotel_item.unit = "18"
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)
    token = _page_csrf(client, "/catalog/units")
    rejected = client.post(
        f"/catalog/units/products/{hotel_item_id}/unit",
        data={"csrf_token": token, "unit": "18"},
        follow_redirects=False,
    )
    assert rejected.status_code == 400
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "18"


def test_hotel_clerk_cannot_rename_shared_piece_unit(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    meal = Product(
        name_ar="وجبة قطعة مشتركة",
        kind=ProductKind.FINAL_SELLABLE,
        unit="قطعة",
        sell_price=10,
        is_active=True,
        show_in_pos=True,
        show_in_shop=True,
    )
    db.add(meal)
    hotel_item = create_hotel_supply_product(db, name_ar="مناديل قطعة فندق", unit="قطعة")
    db.commit()
    meal_id = int(meal.id)
    hotel_item_id = int(hotel_item.id)
    piece = db.query(ProductUnit).filter(ProductUnit.name_ar == "قطعة").one()

    _login_hotel_purchases(client)
    token = _page_csrf(client, "/catalog/units")
    renamed = client.post(
        f"/catalog/units/{piece.id}/edit",
        data={"csrf_token": token, "name_ar": "حبة", "sort_order": "10"},
        follow_redirects=False,
    )
    assert renamed.status_code in (302, 303, 400)
    db.expire_all()
    piece = db.get(ProductUnit, piece.id)
    meal = db.get(Product, meal_id)
    hotel_item = db.get(Product, hotel_item_id)
    assert piece is not None and piece.name_ar == "قطعة"
    assert meal is not None and meal.unit == "قطعة"
    assert hotel_item is not None and hotel_item.unit == "قطعة"


def test_units_add_rejects_invalid_sort_order(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    _login_hotel_purchases(client)
    token = _page_csrf(client, "/catalog/units")
    rejected = client.post(
        "/catalog/units/add",
        data={"csrf_token": token, "name_ar": "عبوة ترتيب", "sort_order": "abc"},
        follow_redirects=False,
    )
    assert rejected.status_code == 400
    db.expire_all()
    assert (
        db.query(ProductUnit).filter(ProductUnit.name_ar == "عبوة ترتيب").one_or_none()
        is None
    )


def test_hotel_clerk_catalog_edit_keeps_hotel_unit_like_bag(app_db) -> None:
    _app, client, db = app_db
    _ensure_hotel_purchases_user(db)
    ensure_default_units(db)
    hotel_item = create_hotel_supply_product(db, name_ar="مسحوق غسيل فندق", unit="كيس")
    db.commit()
    hotel_item_id = int(hotel_item.id)

    _login_hotel_purchases(client)
    token = _page_csrf(client, f"/catalog/products/{hotel_item_id}/edit")
    updated = client.post(
        f"/catalog/products/{hotel_item_id}/edit",
        data={
            "csrf_token": token,
            "name_ar": "مسحوق غسيل فندق",
            "unit": "كيس",
            "kind": "STOCK_ONLY",
            "reorder_level": "0",
        },
        follow_redirects=False,
    )
    assert updated.status_code in (302, 303), updated.text[:400]
    db.expire_all()
    hotel_item = db.get(Product, hotel_item_id)
    assert hotel_item is not None
    assert hotel_item.unit == "كيس"

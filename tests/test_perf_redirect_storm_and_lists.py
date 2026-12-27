"""أداء: منع إعادة توجيه استطلاعات الواجهة، وتجميع أرصدة/مدفوعات القوائم."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

_DB_NAME = f"./tests/test_perf_storm_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["SYNC_ENABLED"] = "false"

from app.main import create_app  # noqa: E402
from app.perf_middleware import install_sqlalchemy_query_counter  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_engine, get_session_factory, reset_engine  # noqa: E402
from modules.authz.domain_scope import domain_scope_redirect_path  # noqa: E402
from modules.authz.kiosk import kiosk_allowed_path, laundry_kiosk_allowed_path  # noqa: E402
from modules.authz.models import Role, User  # noqa: E402
from modules.authz.permissions import CATALOG_PURCHASES_ROLE_NAME_AR  # noqa: E402
from modules.authz.service import KDS_WORKER_ROLE_NAME_AR, hash_password  # noqa: E402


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
def client():
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    _fresh_db()
    app = create_app()
    install_sqlalchemy_query_counter(get_engine())
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _login(client, username: str = "admin", password: str = "admin123") -> None:
    client.cookies.clear()
    r = client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _ensure_user(username: str, password: str, role_name: str, view_scope: str) -> None:
    Session = get_session_factory()
    with Session() as db:
        role = db.query(Role).filter(Role.name_ar == role_name).one()
        user = db.query(User).filter(User.username == username).one_or_none()
        if user is None:
            user = User(
                username=username,
                password_hash=hash_password(password),
                is_active=True,
                view_scope=view_scope,
                roles=[role],
            )
            db.add(user)
        else:
            user.password_hash = hash_password(password)
            user.view_scope = view_scope
            user.roles = [role]
            user.is_active = True
        db.commit()


def _hotel_clerk_ns():
    role = SimpleNamespace(
        name_ar=CATALOG_PURCHASES_ROLE_NAME_AR,
        permissions=[
            SimpleNamespace(code="catalog:write"),
            SimpleNamespace(code="purchases:invoices"),
        ],
    )
    return SimpleNamespace(
        username="hotel_purchases",
        view_scope="hotel",
        roles=[role],
        permission_grants=[],
        permission_denies=[],
    )


def test_scoped_users_keep_header_poll_paths():
    clerk = _hotel_clerk_ns()
    for path in (
        "/api/sync/local-status",
        "/admin/activity/api/count",
        "/favicon.ico",
    ):
        assert domain_scope_redirect_path(clerk, path) is None, path
        assert kiosk_allowed_path(path) is True, path
        assert laundry_kiosk_allowed_path(path) is True, path


def test_hotel_purchases_clerk_header_polls_are_not_html_redirects(client):
    _ensure_user(
        "hotel_purchases",
        "HotelBuy2026",
        CATALOG_PURCHASES_ROLE_NAME_AR,
        "hotel",
    )
    _login(client, "hotel_purchases", "HotelBuy2026")
    status = client.get("/api/sync/local-status", follow_redirects=False)
    assert status.status_code == 200, status.headers.get("location")
    assert status.headers.get("content-type", "").startswith("application/json")
    count = client.get("/admin/activity/api/count", follow_redirects=False)
    assert count.status_code != 302, count.headers.get("location")
    assert count.status_code in (200, 403)
    fav = client.get("/favicon.ico", follow_redirects=False)
    assert fav.status_code in (200, 204)
    assert fav.status_code != 302


def test_cashier_kiosk_header_polls_are_not_pos_redirects(client):
    _ensure_user("cashier_storm", "cashier123", "كاشير", "restaurant")
    _login(client, "cashier_storm", "cashier123")
    status = client.get("/api/sync/local-status", follow_redirects=False)
    assert status.status_code == 200, status.headers.get("location")
    fav = client.get("/favicon.ico", follow_redirects=False)
    assert fav.status_code in (200, 204)


def test_kds_worker_header_polls_are_not_kds_redirects(client):
    _ensure_user("kds_storm", "kds12345", KDS_WORKER_ROLE_NAME_AR, "restaurant")
    _login(client, "kds_storm", "kds12345")
    status = client.get("/api/sync/local-status", follow_redirects=False)
    assert status.status_code == 200, status.headers.get("location")
    fav = client.get("/favicon.ico", follow_redirects=False)
    assert fav.status_code in (200, 204)


def test_missing_brand_logo_is_not_emitted():
    from modules.branding.service import _logo_url

    assert _logo_url("logo-does-not-exist-storm.png") == ""


def _seed_hotel_purchases(n: int = 25) -> None:
    from modules.catalog.models import Product, ProductKind
    from modules.hotel.supply_service import (
        create_hotel_supply_product,
        ensure_hotel_warehouse,
    )
    from modules.payments.models import PaymentMethod, Purchase, PurchaseKind, PurchaseLine
    from modules.payments.service import ensure_supplier_credit_payment_method
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        hotel = ensure_hotel_warehouse(db)
        product = create_hotel_supply_product(
            db,
            name_ar="مستلزم أداء",
            unit="قطعة",
        )
        pm = ensure_supplier_credit_payment_method(db)
        if pm is None:
            pm = db.scalar(select(PaymentMethod).limit(1))
        assert product is not None and pm is not None
        for i in range(n):
            purchase = Purchase(
                payment_method_id=int(pm.id),
                warehouse_id=int(hotel.id),
                kind=PurchaseKind.INVENTORY,
                supplier=f"مورد-{i}",
                amount=Decimal("20.000"),
            )
            db.add(purchase)
            db.flush()
            db.add(
                PurchaseLine(
                    purchase_id=int(purchase.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_cost=Decimal("20.000"),
                    line_total=Decimal("20.000"),
                )
            )
        db.commit()
        _ = Product, ProductKind


def test_hotel_purchases_list_query_count_bounded(client):
    _seed_hotel_purchases(25)
    _login(client)
    r = client.get("/admin/hotel/purchases", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    # قبل الإصلاح: استعلاما مدفوعات لكل فاتورة → 50+ فوق تحميل الصفحة
    assert qcount <= 40, f"hotel purchases SQL too high: {qcount}"


def _seed_stock_products(n: int = 40) -> None:
    from modules.catalog.models import Product, ProductKind
    from modules.inventory.models import StockMovement, StockMovementType, Warehouse
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        warehouse = db.scalar(select(Warehouse).limit(1))
        assert warehouse is not None
        for i in range(n):
            product = Product(
                name_ar=f"صنف مخزون {i}",
                kind=ProductKind.STOCK_ONLY,
                sell_price=Decimal("5.000"),
                unit="قطعة",
                is_active=True,
            )
            db.add(product)
            db.flush()
            db.add(
                StockMovement(
                    warehouse_id=int(warehouse.id),
                    product_id=int(product.id),
                    movement_type=StockMovementType.PURCHASE,
                    quantity=Decimal("3"),
                )
            )
        db.commit()


def test_inventory_page_query_count_bounded(client):
    _seed_stock_products(40)
    _login(client)
    r = client.get("/inventory", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    # قبل الإصلاح: get_balance لكل صنف مرتين تقريباً → 80+
    assert qcount <= 50, f"/inventory SQL too high: {qcount}"


def _seed_catalog_products(n: int = 40) -> None:
    from modules.catalog.models import Product, ProductKind

    Session = get_session_factory()
    with Session() as db:
        for i in range(n):
            db.add(
                Product(
                    name_ar=f"صنف كتالوج {i}",
                    kind=ProductKind.FINAL_SELLABLE,
                    sell_price=Decimal("8.000"),
                    unit="قطعة",
                    is_active=True,
                    show_in_pos=True,
                )
            )
        db.commit()


def test_catalog_products_query_count_bounded(client):
    _seed_catalog_products(40)
    _login(client)
    r = client.get("/catalog/products", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    # قبل الإصلاح: db.get + استعلام تركيبة لكل صنف → 80+
    assert qcount <= 40, f"/catalog/products SQL too high: {qcount}"


def test_hotel_supplies_query_count_bounded(client):
    from modules.hotel.supply_service import create_hotel_supply_product

    Session = get_session_factory()
    with Session() as db:
        for i in range(30):
            create_hotel_supply_product(db, name_ar=f"مستلزم مخزن {i}", unit="قطعة")
        db.commit()
    _login(client)
    r = client.get("/admin/hotel/supplies", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    assert qcount <= 50, f"/admin/hotel/supplies SQL too high: {qcount}"


def test_kds_poll_includes_board_sig(client):
    _login(client)
    r = client.get("/admin/kds/poll.json")
    assert r.status_code == 200
    body = r.json()
    assert "board_sig" in body
    assert isinstance(body["board_sig"], str)


def test_hotel_clerk_pos_polls_are_not_html_redirects(client):
    """تبويب POS قديم بعد تبديل الجلسة لا يعيد تحميل صفحة المشتريات كاملة."""
    _ensure_user(
        "hotel_purchases",
        "HotelBuy2026",
        CATALOG_PURCHASES_ROLE_NAME_AR,
        "hotel",
    )
    _login(client, "hotel_purchases", "HotelBuy2026")
    live = client.get(
        "/pos/live",
        follow_redirects=False,
        headers={"HX-Request": "true"},
    )
    assert live.status_code != 302, live.headers.get("location")
    assert live.status_code in (204, 401, 403)
    rails = client.get("/pos/web-chat-rails", follow_redirects=False)
    assert rails.status_code != 302, rails.headers.get("location")
    assert rails.status_code in (204, 401, 403)
    rejected = client.get("/pos/kds-rejected.json", follow_redirects=False)
    assert rejected.status_code != 302, rejected.headers.get("location")
    # التنقل العادي يبقى محصوراً في مجال الفندق
    pos = client.get("/pos", follow_redirects=False)
    assert pos.status_code == 302
    assert "/admin/hotel/purchases" in (pos.headers.get("location") or "")


def test_kds_worker_pos_polls_are_not_kds_html_redirects(client):
    _ensure_user("kds_storm", "kds12345", KDS_WORKER_ROLE_NAME_AR, "restaurant")
    _login(client, "kds_storm", "kds12345")
    live = client.get(
        "/pos/live",
        follow_redirects=False,
        headers={"HX-Request": "true"},
    )
    assert live.status_code != 302, live.headers.get("location")
    rails = client.get("/pos/web-chat-rails", follow_redirects=False)
    assert rails.status_code != 302, rails.headers.get("location")


def _seed_wallet_credit_customers(n: int = 12) -> None:
    from datetime import date, timedelta

    from modules.customers.models import Customer
    from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind
    from modules.hotel.models import HotelRoom, HotelRoomType

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع محفظة", base_price=Decimal("80"), is_active=True)
        db.add(rt)
        db.flush()
        room = HotelRoom(
            number=f"W-{uuid.uuid4().hex[:4]}",
            room_type_id=rt.id,
            property_id=1,
            is_active=True,
            name_ar="شقة محفظة",
        )
        db.add(room)
        db.flush()
        today = date.today()
        for i in range(n):
            cust = Customer(
                phone=f"0917{i:06d}",
                name=f"عميل محفظة {i}",
                wallet_balance=Decimal("25.000"),
                is_active=True,
            )
            db.add(cust)
            db.flush()
            db.add(
                HotelBooking(
                    reference=f"WC{uuid.uuid4().hex[:8]}",
                    room_type_id=rt.id,
                    room_id=room.id,
                    customer_id=int(cust.id),
                    guest_name=cust.name or "نزيل",
                    check_in=today,
                    check_out=today + timedelta(days=2),
                    booking_status=BookingStatus.CONFIRMED,
                    record_kind=RecordKind.BOOKING,
                )
            )
        db.commit()


def test_hotel_purchases_cold_badges_query_count_bounded(client):
    from modules.hotel.nav_badges import invalidate_hotel_nav_badges

    _seed_wallet_credit_customers(12)
    invalidate_hotel_nav_badges()
    _login(client)
    r = client.get("/admin/hotel/purchases", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    # الصفحة بلا شريط تنقل الفندق؛ لا تُحسب شارات المحفظة/الفوليو هنا
    assert qcount <= 40, f"hotel purchases cold SQL too high: {qcount}"


def test_wallet_credits_nav_badge_query_count_bounded(client):
    from app.perf_middleware import enable_sql_query_counting, get_sql_query_count
    from modules.customers.wallet_credits import wallet_credits_nav_badge_count
    from modules.hotel.nav_badges import hotel_nav_badge_counts, invalidate_hotel_nav_badges

    _seed_wallet_credit_customers(12)
    invalidate_hotel_nav_badges()
    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        n = wallet_credits_nav_badge_count(db)
        qcount = get_sql_query_count()
    assert n >= 0
    assert qcount <= 20, f"wallet credit badge SQL too high: {qcount}"
    invalidate_hotel_nav_badges()
    with Session() as db:
        enable_sql_query_counting()
        hotel_nav_badge_counts(db)
        badge_q = get_sql_query_count()
    assert badge_q <= 45, f"hotel nav badges SQL too high: {badge_q}"


def _seed_rooms_without_manual_price(n: int = 18) -> None:
    from modules.hotel.models import HotelRoom, HotelRoomType

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع لوحة", base_price=Decimal("90"), is_active=True)
        db.add(rt)
        db.flush()
        for i in range(n):
            db.add(
                HotelRoom(
                    number=f"D-{i:03d}-{uuid.uuid4().hex[:3]}",
                    room_type_id=rt.id,
                    property_id=1,
                    is_active=True,
                    name_ar=f"شقة لوحة {i}",
                    nightly_price=None,
                )
            )
        db.commit()


def test_hotel_dashboard_query_count_bounded_with_many_rooms(client):
    from modules.hotel.nav_badges import invalidate_hotel_nav_badges

    _seed_rooms_without_manual_price(18)
    invalidate_hotel_nav_badges()
    _login(client)
    r = client.get("/admin/hotel/dashboard", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    # قبل الإصلاح: تسعير/أحداث لكل شقة + شارات المحفظة
    assert qcount <= 80, f"hotel dashboard SQL too high: {qcount}"


def test_local_status_cached_poll_skips_repeat_sql(client):
    from modules.sync.service import invalidate_sync_status_cache

    _login(client)
    invalidate_sync_status_cache()
    first = client.get("/api/sync/local-status")
    assert first.status_code == 200
    second = client.get("/api/sync/local-status")
    assert second.status_code == 200
    qcount = int(second.headers.get("x-db-query-count") or 0)
    assert qcount == 0, f"cached local-status still queried SQL: {qcount}"
    assert second.json().get("mode") == "offline_first"


def test_dashboard_live_query_count_tighter(client):
    _login(client)
    r = client.get("/dashboard", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    assert qcount <= 90, f"/dashboard SQL too high: {qcount}"

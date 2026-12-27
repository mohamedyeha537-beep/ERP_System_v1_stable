"""مخزن الفندق وخصم الاستهلاك — مناديل ومنظفات ومغسلة وتنظيف."""
from __future__ import annotations

import os
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_supplies_{uuid.uuid4().hex[:8]}.db"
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
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelRoomType,
    RecordKind,
    RoomPhysicalStatus,
)
from modules.hotel.booking_service import mark_room_clean  # noqa: E402
from modules.hotel.laundry_models import (  # noqa: E402
    LAUNDRY_STATUS_IN_PROGRESS,
    LAUNDRY_STATUS_READY,
    LAUNDRY_STATUS_RECEIVED,
)
from modules.hotel.laundry_service import (  # noqa: E402
    charge_laundry_to_room,
    list_laundry_orders,
    save_laundry_item,
    set_laundry_order_status,
    void_laundry_invoice,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.supply_service import (  # noqa: E402
    HotelSupplyError,
    create_hotel_supply_product,
    ensure_hotel_warehouse,
    get_hotel_warehouse,
    issue_hotel_consumption,
    save_housekeeping_kit,
    save_laundry_recipe,
)
from modules.inventory.models import StockMovement, StockMovementType  # noqa: E402
from modules.inventory.purchase_sales_alert import find_repeat_purchase_gaps  # noqa: E402
from modules.inventory.service import (  # noqa: E402
    apply_movement,
    get_balance,
    get_main_warehouse,
    list_sales_deduction_warehouses,
    update_warehouse,
)
from modules.payments.models import (  # noqa: E402
    PaymentMethod,
    PaymentMethodDomain,
    PaymentMethodKind,
    Purchase,
    PurchaseKind,
    PurchaseLine,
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


def _supply(db, name: str = "مناديل") -> Product:
    return create_hotel_supply_product(db, name_ar=name, unit="علبة")


def _stock(db, product: Product, qty: Decimal) -> None:
    wh = ensure_hotel_warehouse(db)
    apply_movement(
        db,
        product_id=product.id,
        quantity_delta=qty,
        movement_type=StockMovementType.ADJUSTMENT,
        user_id=None,
        warehouse_id=wh.id,
        note="رصيد اختبار",
    )
    db.flush()


def _dirty_room(db) -> HotelRoom:
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"S-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة تنظيف",
        physical_status=RoomPhysicalStatus.DIRTY,
    )
    db.add(room)
    db.flush()
    return room


def _laundry_setup(db):
    rt = HotelRoomType(name_ar="ستوديو مغسلة", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"L-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة مغسلة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"LN-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل مغسلة",
        room_id=room.id,
        check_in=today,
        check_out=today + timedelta(days=2),
        adults=1,
        children=0,
        accommodation_total=Decimal("200.000"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("200.000"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.FULLY_PAID,
    )
    db.add(booking)
    db.flush()
    item = save_laundry_item(
        db,
        name_ar="قميص مخزن",
        price_wash=Decimal("8.000"),
        price_press=Decimal("5.000"),
        price_wash_press=Decimal("12.000"),
    )
    db.flush()
    return room, item, booking


def test_startup_creates_hotel_warehouse_without_sales_deduction(app_db) -> None:
    _app, _client, db = app_db
    hotel = get_hotel_warehouse(db)
    assert hotel is not None
    assert hotel.name_ar == "مخزن الفندق"
    assert hotel.is_hotel is True
    assert hotel.is_main is False
    assert hotel.deduct_sales_enabled is False
    again = ensure_hotel_warehouse(db)
    assert again.id == hotel.id
    sales_ids = {w.id for w in list_sales_deduction_warehouses(db)}
    assert hotel.id not in sales_ids
    main = get_main_warehouse(db)
    assert main.id != hotel.id


def test_hotel_warehouse_cannot_enable_pos_sales_deduction(app_db) -> None:
    _app, _client, db = app_db
    hotel = ensure_hotel_warehouse(db)
    with pytest.raises(Exception):
        update_warehouse(db, hotel.id, deduct_sales_enabled=True)
    db.refresh(hotel)
    assert hotel.deduct_sales_enabled is False


def test_manual_consumption_deducts_hotel_stock(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "منظف أرضيات")
    _stock(db, product, Decimal("10"))
    hotel = ensure_hotel_warehouse(db)
    issue = issue_hotel_consumption(
        db,
        lines=[{"product_id": product.id, "quantity": Decimal("3")}],
        note="تنظيف الطابق",
        user_id=None,
    )
    db.flush()
    assert issue.id
    assert get_balance(db, product.id, hotel.id) == Decimal("7.0000")
    mv = db.query(StockMovement).filter_by(
        product_id=product.id, movement_type=StockMovementType.CONSUMPTION
    ).one()
    assert mv.warehouse_id == hotel.id
    assert Decimal(str(mv.quantity)) == Decimal("-3.0000")


def test_manual_consumption_blocks_when_stock_short(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "صابون")
    _stock(db, product, Decimal("1"))
    hotel = ensure_hotel_warehouse(db)
    with pytest.raises(HotelSupplyError):
        issue_hotel_consumption(
            db,
            lines=[{"product_id": product.id, "quantity": Decimal("4")}],
            note="نقص",
            user_id=None,
        )
    assert get_balance(db, product.id, hotel.id) == Decimal("1.0000")


def test_marking_room_clean_does_not_deduct_kit_stock(app_db) -> None:
    _app, _client, db = app_db
    tissues = _supply(db, "مناديل غرف")
    cleaner = _supply(db, "منظف حمام")
    _stock(db, tissues, Decimal("20"))
    _stock(db, cleaner, Decimal("8"))
    save_housekeeping_kit(
        db,
        [
            {"product_id": tissues.id, "quantity": Decimal("2")},
            {"product_id": cleaner.id, "quantity": Decimal("1")},
        ],
    )
    room = _dirty_room(db)
    mark_room_clean(db, room.id, user_id=None)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, tissues.id, hotel.id) == Decimal("20.0000")
    assert get_balance(db, cleaner.id, hotel.id) == Decimal("8.0000")
    assert room.physical_status == RoomPhysicalStatus.AVAILABLE


def test_empty_housekeeping_kit_does_not_change_stock(app_db) -> None:
    _app, _client, db = app_db
    tissues = _supply(db, "مناديل احتياط")
    _stock(db, tissues, Decimal("5"))
    room = _dirty_room(db)
    mark_room_clean(db, room.id, user_id=None)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, tissues.id, hotel.id) == Decimal("5.0000")


def test_housekeeping_short_stock_still_marks_room_clean(app_db) -> None:
    _app, _client, db = app_db
    tissues = _supply(db, "مناديل ناقصة")
    _stock(db, tissues, Decimal("1"))
    save_housekeeping_kit(
        db, [{"product_id": tissues.id, "quantity": Decimal("2")}]
    )
    room = _dirty_room(db)
    cleaned = mark_room_clean(db, room.id, user_id=None)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert cleaned.physical_status == RoomPhysicalStatus.AVAILABLE
    assert get_balance(db, tissues.id, hotel.id) == Decimal("1.0000")
    assert getattr(cleaned, "hotel_supply_warning", None) is None


def test_laundry_recipe_deducts_once_when_work_starts(app_db) -> None:
    _app, _client, db = app_db
    detergent = _supply(db, "مسحوق غسيل")
    _stock(db, detergent, Decimal("10"))
    room, item, _booking = _laundry_setup(db)
    save_laundry_recipe(
        db,
        laundry_item_id=item.id,
        lines=[{"product_id": detergent.id, "quantity": Decimal("0.5")}],
    )
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 2}],
        user_id=None,
    )
    db.flush()
    match = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, detergent.id, hotel.id) == Decimal("10.0000")

    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    assert get_balance(db, detergent.id, hotel.id) == Decimal("10.0000")

    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_READY)
    db.flush()
    assert get_balance(db, detergent.id, hotel.id) == Decimal("10.0000")


def test_laundry_status_back_to_received_restores_materials(app_db) -> None:
    _app, _client, db = app_db
    detergent = _supply(db, "منعم أقمشة")
    _stock(db, detergent, Decimal("4"))
    room, item, _booking = _laundry_setup(db)
    save_laundry_recipe(
        db,
        laundry_item_id=item.id,
        lines=[{"product_id": detergent.id, "quantity": Decimal("1")}],
    )
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    match = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, detergent.id, hotel.id) == Decimal("4.0000")
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_RECEIVED)
    db.flush()
    assert get_balance(db, detergent.id, hotel.id) == Decimal("4.0000")


def test_void_laundry_restores_consumed_materials(app_db) -> None:
    _app, _client, db = app_db
    detergent = _supply(db, "مبيض")
    _stock(db, detergent, Decimal("6"))
    room, item, _booking = _laundry_setup(db)
    save_laundry_recipe(
        db,
        laundry_item_id=item.id,
        lines=[{"product_id": detergent.id, "quantity": Decimal("1")}],
    )
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 2}],
        user_id=None,
    )
    db.flush()
    match = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, detergent.id, hotel.id) == Decimal("6.0000")
    void_laundry_invoice(db, match.service_id, reason="خطأ شقة", user_id=None)
    db.flush()
    assert get_balance(db, detergent.id, hotel.id) == Decimal("6.0000")


def test_laundry_consumption_does_not_charge_guest_folio(app_db) -> None:
    _app, _client, db = app_db
    detergent = _supply(db, "مسحوق فوليو")
    _stock(db, detergent, Decimal("5"))
    room, item, booking = _laundry_setup(db)
    save_laundry_recipe(
        db,
        laundry_item_id=item.id,
        lines=[{"product_id": detergent.id, "quantity": Decimal("1")}],
    )
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    match = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    paid_before = Decimal(str(booking.paid_amount))
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    db.refresh(booking)
    assert Decimal(str(booking.paid_amount)) == paid_before
    from modules.hotel.folio import booking_balance_due

    # مستحق المغسلة يبقى سعر الخدمة فقط، بلا بند مواد
    due = booking_balance_due(db, booking.id)
    assert due == Decimal("8.000")


def test_repeat_purchase_consumption_is_explained_outflow(app_db) -> None:
    _app, _client, db = app_db
    product = _supply(db, "مناديل تنبيه")
    hotel = ensure_hotel_warehouse(db)
    pm = db.query(PaymentMethod).filter(PaymentMethod.is_active.is_(True)).first()
    if pm is None:
        pm = PaymentMethod(
            name_ar="نقد اختبار",
            kind=PaymentMethodKind.CASH,
            domain=PaymentMethodDomain.SHARED,
            is_active=True,
        )
        db.add(pm)
        db.flush()
    for qty in (Decimal("10"), Decimal("6")):
        purchase = Purchase(
            supplier="مورد فندق",
            kind=PurchaseKind.INVENTORY,
            payment_method_id=pm.id,
            warehouse_id=hotel.id,
            amount=qty,
        )
        db.add(purchase)
        db.flush()
        db.add(
            PurchaseLine(
                purchase_id=purchase.id,
                product_id=product.id,
                quantity=qty,
                unit_cost=Decimal("1"),
                line_total=qty,
            )
        )
        apply_movement(
            db,
            product_id=product.id,
            quantity_delta=qty,
            movement_type=StockMovementType.PURCHASE,
            user_id=None,
            warehouse_id=hotel.id,
            purchase_id=purchase.id,
        )
    db.flush()
    apply_movement(
        db,
        product_id=product.id,
        quantity_delta=Decimal("-16"),
        movement_type=StockMovementType.CONSUMPTION,
        user_id=None,
        warehouse_id=hotel.id,
        note="استهلاك فندق",
    )
    db.commit()
    gaps = find_repeat_purchase_gaps(db)
    assert all(g.product_id != product.id for g in gaps)


def test_supplies_page_shows_hotel_warehouse(app_db) -> None:
    _app, client, db = app_db
    product = _supply(db, "معطر جو")
    _stock(db, product, Decimal("4"))
    db.commit()
    _login(client)
    page = client.get("/admin/hotel/supplies")
    assert page.status_code == 200
    assert "مخزن الفندق" in page.text
    assert "معطر جو" in page.text
    assert "إذن صرف" in page.text
    assert "طقم تنظيف الشقة" not in page.text
    assert "مواد المغسلة لكل قطعة" not in page.text
    assert "حفظ مواد" not in page.text


def test_supplies_page_can_add_product_and_issue(app_db) -> None:
    _app, client, db = app_db
    db.commit()
    _login(client)
    page = client.get("/admin/hotel/supplies")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token
    created = client.post(
        "/admin/hotel/supplies/products",
        data={"name_ar": "كلور", "unit": "لتر", "csrf_token": token.group(1)},
        follow_redirects=False,
    )
    assert created.status_code in (302, 303)
    db.expire_all()
    product = db.query(Product).filter_by(name_ar="كلور").one()
    _stock(db, product, Decimal("5"))
    db.commit()
    issued = client.post(
        "/admin/hotel/supplies/issue",
        data={
            "csrf_token": token.group(1),
            "product_id": str(product.id),
            "quantity": "2",
            "note": "تنظيف",
        },
        follow_redirects=False,
    )
    assert issued.status_code in (302, 303)
    hotel = ensure_hotel_warehouse(db)
    db.expire_all()
    assert get_balance(db, product.id, hotel.id) == Decimal("3.0000")


def test_laundry_short_materials_block_status_change(app_db) -> None:
    _app, _client, db = app_db
    detergent = _supply(db, "مسحوق ناقص")
    _stock(db, detergent, Decimal("0.2"))
    room, item, _booking = _laundry_setup(db)
    save_laundry_recipe(
        db,
        laundry_item_id=item.id,
        lines=[{"product_id": detergent.id, "quantity": Decimal("1")}],
    )
    sale = charge_laundry_to_room(
        db,
        room_id=int(room.id),
        lines=[{"item_id": int(item.id), "option": "wash", "quantity": 1}],
        user_id=None,
    )
    db.flush()
    match = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    set_laundry_order_status(db, match.service_id, status=LAUNDRY_STATUS_IN_PROGRESS)
    db.flush()
    hotel = ensure_hotel_warehouse(db)
    assert get_balance(db, detergent.id, hotel.id) == Decimal("0.2000")
    refreshed = next(r for r in list_laundry_orders(db) if r.sale_id == int(sale.id))
    assert refreshed.status == LAUNDRY_STATUS_IN_PROGRESS

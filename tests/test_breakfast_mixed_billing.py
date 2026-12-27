"""إفطار مشمول يبقى مجانياً حتى مع أصناف إضافية؛ الزبون يدفع الزائد فقط."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_breakfast_mixed_{uuid.uuid4().hex[:8]}.db"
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
from modules.authz.models import User  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    check_in_booking,
    create_booking,
    record_payment,
)
from modules.hotel.breakfast_settle import (  # noqa: E402
    sale_is_hotel_breakfast,
    sale_looks_like_hotel_breakfast,
)
from modules.hotel.models import HotelRoom, HotelRoomType, RoomCharge  # noqa: E402
from modules.inventory.service import apply_movement, get_main_warehouse  # noqa: E402
from modules.inventory.models import StockMovementType  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.refunds.service import create_sale_return, sale_outstanding_total  # noqa: E402
from modules.sales.models import SaleContext, SaleStatus  # noqa: E402
from modules.sales.service import (  # noqa: E402
    add_or_increment_line_to_sale,
    complete_sale,
    create_draft_sale,
    remove_line,
)
from modules.settings.service import set_setting  # noqa: E402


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
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def _sellable(db, name: str, price: str, *, breakfast: bool = False) -> Product:
    product = Product(
        name_ar=name,
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
        is_hotel_breakfast=breakfast,
    )
    db.add(product)
    db.flush()
    warehouse = get_main_warehouse(db)
    apply_movement(
        db,
        product_id=int(product.id),
        quantity_delta=Decimal("50"),
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=int(warehouse.id),
        note="seed breakfast mixed",
    )
    db.flush()
    return product


def _line_for(sale, product_id: int):
    return next(ln for ln in sale.lines if int(ln.product_id) == int(product_id))


def _mixed_draft(db, *, context=SaleContext.ROOM):
    set_setting(db, "hotel_breakfast_included_enabled", "1")
    breakfast = _sellable(db, "افطار نزيل فندق", "20.000", breakfast=True)
    tea = _sellable(db, "شاي", "5.000")
    sale = create_draft_sale(db, user_id=1)
    sale.context_type = context
    db.flush()
    add_or_increment_line_to_sale(db, sale.id, breakfast.id, Decimal("1"), user_id=1)
    add_or_increment_line_to_sale(db, sale.id, tea.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    return sale, breakfast, tea


def test_mixed_breakfast_keeps_breakfast_free_and_charges_extras(db) -> None:
    sale, breakfast, tea = _mixed_draft(db)
    bf_line = _line_for(sale, breakfast.id)
    tea_line = _line_for(sale, tea.id)
    assert Decimal(str(bf_line.unit_price)) == Decimal("20.000")
    assert Decimal(str(bf_line.line_total)) == Decimal("0.000")
    assert Decimal(str(tea_line.line_total)) == Decimal("5.000")
    assert Decimal(str(sale.total)) == Decimal("5.000")
    assert sale_looks_like_hotel_breakfast(db, sale) is False
    assert sale_is_hotel_breakfast(db, sale) is False


def test_removing_extras_restores_breakfast_only_total(db) -> None:
    sale, breakfast, tea = _mixed_draft(db)
    tea_line = _line_for(sale, tea.id)
    remove_line(db, sale.id, tea_line.id)
    db.flush()
    db.refresh(sale)
    bf_line = _line_for(sale, breakfast.id)
    assert Decimal(str(bf_line.line_total)) == Decimal("20.000")
    assert Decimal(str(sale.total)) == Decimal("20.000")
    assert sale_is_hotel_breakfast(db, sale) is True


def test_pure_breakfast_keeps_hotel_cost_amount(db) -> None:
    set_setting(db, "hotel_breakfast_included_enabled", "1")
    breakfast = _sellable(db, "افطار نزيل فندق", "20.000", breakfast=True)
    sale = create_draft_sale(db, user_id=1)
    sale.context_type = SaleContext.ROOM
    db.flush()
    add_or_increment_line_to_sale(db, sale.id, breakfast.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert Decimal(str(sale.total)) == Decimal("20.000")
    assert sale_is_hotel_breakfast(db, sale) is True


def test_setting_off_charges_breakfast_with_extras(db) -> None:
    set_setting(db, "hotel_breakfast_included_enabled", "0")
    breakfast = _sellable(db, "افطار نزيل فندق", "20.000", breakfast=True)
    tea = _sellable(db, "شاي", "5.000")
    sale = create_draft_sale(db, user_id=1)
    sale.context_type = SaleContext.ROOM
    db.flush()
    add_or_increment_line_to_sale(db, sale.id, breakfast.id, Decimal("1"), user_id=1)
    add_or_increment_line_to_sale(db, sale.id, tea.id, Decimal("1"), user_id=1)
    db.flush()
    db.refresh(sale)
    assert Decimal(str(sale.total)) == Decimal("25.000")


def test_direct_pay_outstanding_is_extras_only(db) -> None:
    sale, breakfast, tea = _mixed_draft(db, context=SaleContext.TABLE)
    complete_sale(db, sale.id, user_id=1)
    db.flush()
    db.refresh(sale)
    assert sale.status == SaleStatus.COMPLETED
    assert Decimal(str(sale.total)) == Decimal("5.000")
    assert sale_outstanding_total(db, sale.id) == Decimal("5.000")


def _checked_in_room(db):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"B{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل إفطار مختلط",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=Decimal(str(booking.accommodation_total)),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    check_in_booking(db, int(booking.id), room_id=int(room.id), user_id=uid)
    db.flush()
    return room, booking, uid


def test_room_charge_posts_extras_only(db) -> None:
    room, booking, uid = _checked_in_room(db)
    sale, breakfast, tea = _mixed_draft(db, context=SaleContext.ROOM)
    sale.booking_id = int(booking.id)
    db.flush()
    complete_sale(db, sale.id, user_id=uid, room_id=int(room.id), guest_name=booking.guest_name)
    db.flush()
    from sqlalchemy import select

    rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == int(sale.id)))
    assert rc is not None
    db.refresh(sale)
    assert Decimal(str(sale.total)) == Decimal("5.000")
    assert rc.folio_side != "HOTEL"
    assert rc.service_code != "BREAKFAST"
    guest_amount = Decimal(str(rc.guest_amount if rc.guest_amount is not None else sale.total))
    assert guest_amount == Decimal("5.000")
    assert sale_outstanding_total(db, sale.id) == Decimal("5.000")
    assert sale_is_hotel_breakfast(db, sale) is False


def test_refund_breakfast_on_mixed_invoice_is_zero(db) -> None:
    sale, breakfast, tea = _mixed_draft(db, context=SaleContext.TABLE)
    complete_sale(db, sale.id, user_id=1)
    db.flush()
    db.refresh(sale)
    bf_line = _line_for(sale, breakfast.id)
    tea_line = _line_for(sale, tea.id)
    from modules.payments.models import PaymentMethod, PaymentMethodDomain, PaymentMethodKind
    from modules.payments.service import record_sale_payment
    from sqlalchemy import select

    cash = db.scalar(select(PaymentMethod).where(PaymentMethod.name_ar == "كاش مطعم اختبار"))
    if cash is None:
        cash = PaymentMethod(
            name_ar="كاش مطعم اختبار",
            kind=PaymentMethodKind.CASH,
            is_active=True,
            can_receive=True,
            can_pay=True,
            business_domain=PaymentMethodDomain.RESTAURANT,
        )
        db.add(cash)
        db.flush()
    record_sale_payment(db, sale.id, int(cash.id), Decimal("5.000"))
    db.flush()
    ret = create_sale_return(
        db,
        sale_id=int(sale.id),
        lines=[(int(bf_line.id), Decimal("1"))],
        created_by_id=1,
        reason="إرجاع إفطار مشمول",
    )
    assert Decimal(str(ret.total)) == Decimal("0.000")
    tea_ret = create_sale_return(
        db,
        sale_id=int(sale.id),
        lines=[(int(tea_line.id), Decimal("1"))],
        created_by_id=1,
        reason="إرجاع الشاي",
        refund_payment_method_id=int(cash.id),
    )
    assert Decimal(str(tea_ret.total)) == Decimal("5.000")


def test_refund_extras_first_still_allows_breakfast_return(db) -> None:
    sale, breakfast, tea = _mixed_draft(db, context=SaleContext.TABLE)
    complete_sale(db, sale.id, user_id=1)
    db.flush()
    db.refresh(sale)
    bf_line = _line_for(sale, breakfast.id)
    tea_line = _line_for(sale, tea.id)
    from modules.payments.models import PaymentMethod, PaymentMethodDomain, PaymentMethodKind
    from modules.payments.service import record_sale_payment
    from sqlalchemy import select

    cash = db.scalar(select(PaymentMethod).where(PaymentMethod.name_ar == "كاش مطعم اختبار"))
    if cash is None:
        cash = PaymentMethod(
            name_ar="كاش مطعم اختبار",
            kind=PaymentMethodKind.CASH,
            is_active=True,
            can_receive=True,
            can_pay=True,
            business_domain=PaymentMethodDomain.RESTAURANT,
        )
        db.add(cash)
        db.flush()
    record_sale_payment(db, sale.id, int(cash.id), Decimal("5.000"))
    db.flush()
    tea_ret = create_sale_return(
        db,
        sale_id=int(sale.id),
        lines=[(int(tea_line.id), Decimal("1"))],
        created_by_id=1,
        reason="إرجاع الشاي أولاً",
        refund_payment_method_id=int(cash.id),
    )
    assert Decimal(str(tea_ret.total)) == Decimal("5.000")
    bf_ret = create_sale_return(
        db,
        sale_id=int(sale.id),
        lines=[(int(bf_line.id), Decimal("1"))],
        created_by_id=1,
        reason="إرجاع الإفطار بعد الشاي",
    )
    assert Decimal(str(bf_ret.total)) == Decimal("0.000")


def test_mixed_room_breakfast_cost_stays_pending_for_hotel_settle(db) -> None:
    from modules.hotel.breakfast_settle import pending_mixed_breakfast_cost
    from modules.hotel.models import RoomCharge
    from modules.hotel.service import _collect_settle_dues
    from sqlalchemy import select

    room, booking, uid = _checked_in_room(db)
    sale, breakfast, tea = _mixed_draft(db, context=SaleContext.ROOM)
    sale.booking_id = int(booking.id)
    db.flush()
    complete_sale(db, sale.id, user_id=uid, room_id=int(room.id), guest_name=booking.guest_name)
    db.flush()
    db.refresh(sale)
    rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == int(sale.id)))
    assert rc is not None
    assert pending_mixed_breakfast_cost(db, sale) == Decimal("20.000")
    guest_dues = _collect_settle_dues(db, [int(rc.id)], hotel_breakfast_only=False)
    assert guest_dues[0][2] == Decimal("5.000")
    bf_dues = _collect_settle_dues(db, [int(rc.id)], hotel_breakfast_only=True)
    assert bf_dues[0][2] == Decimal("20.000")
    assert rc.is_settled is False

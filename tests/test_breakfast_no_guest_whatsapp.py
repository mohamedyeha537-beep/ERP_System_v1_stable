"""إفطار مشمول: لا واتساب مطالبة عند القيد على الشقة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_breakfast_no_wa_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import create_booking, record_payment  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.service import open_room_charge  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleLine, SaleStatus  # noqa: E402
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
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def test_included_breakfast_room_charge_skips_guest_whatsapp(db):
    set_setting(db, "hotel_breakfast_included_enabled", "1")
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
        guest_name="عثمان اختبار إفطار",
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
    product = Product(
        name_ar="افطار نزيل فندق",
        unit="وجبة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("100.000"),
        is_active=True,
        is_hotel_breakfast=True,
    )
    db.add(product)
    db.flush()
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal("100.000"),
        booking_id=int(booking.id),
        created_by_id=uid,
    )
    db.add(sale)
    db.flush()
    db.add(
        SaleLine(
            sale_id=int(sale.id),
            product_id=int(product.id),
            quantity=Decimal("1"),
            unit_price=Decimal("100.000"),
            line_total=Decimal("100.000"),
        )
    )
    db.flush()

    with patch(
        "modules.notifications.hotel_hooks.emit_hotel_unpaid_service_added"
    ) as emit:
        rc = open_room_charge(
            db,
            sale_id=int(sale.id),
            room_id=int(room.id),
            guest_name="عثمان اختبار إفطار",
            note="إفطار",
            user_id=uid,
            booking_id=int(booking.id),
        )
        emit.assert_not_called()

    assert rc.folio_side == "HOTEL"
    assert Decimal(str(rc.guest_amount or 0)) == Decimal("0")
    assert rc.service_code == "BREAKFAST"

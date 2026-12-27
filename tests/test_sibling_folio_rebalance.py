"""تسوية رصيد شقة دائن مع مستحق شقة أخرى لنفس النزيل — بلا قبض نقدي ثانٍ."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_sibling_folio_{uuid.uuid4().hex[:8]}.db"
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
from modules.customers.service import create_customer  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    GuestType,
    HotelBookingPayment,
)
from modules.hotel.booking_service import (  # noqa: E402
    change_departure_date,
    create_booking,
    record_payment,
)
from modules.hotel.folio import build_folio, clear_folio_cache  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.sibling_folio import rebalance_party_open_folios  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402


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


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _room(db, price: Decimal = Decimal("590.000")):
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=price,
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
        nightly_price=price,
    )
    db.add(room)
    db.flush()
    return rt, room


def _booking(db, *, customer, room_pair, check_in, check_out, phone, name):
    rt, room = room_pair
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name=name,
        guest_phone=phone,
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
        check_in_time="14:00",
        check_out_time="12:00",
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=int(customer.id),
        user_id=_uid(db),
        notify_created=False,
    )
    db.flush()
    return booking


def _pay(db, booking, amount: Decimal) -> None:
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(booking.id),
        amount=amount,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=_uid(db),
        notify=False,
    )
    db.refresh(booking)


def _bal(db, booking_id: int) -> Decimal:
    clear_folio_cache(db)
    return Decimal(str(build_folio(db, int(booking_id)).balance or 0)).quantize(
        Decimal("0.001")
    )


def _payment_count(db) -> int:
    return int(db.query(HotelBookingPayment).count())


def test_shorten_paid_stay_then_second_room_settles_without_new_cash(db) -> None:
    start = date.today() + timedelta(days=1)
    phone = "0912151008"
    customer = create_customer(db, phone=phone, name="بوبكر", customer_type="INDIVIDUAL")
    first = _booking(
        db,
        customer=customer,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=4),
        phone=phone,
        name="بوبكر",
    )
    stay4 = Decimal(str(first.accommodation_total or 0)).quantize(Decimal("0.001"))
    _pay(db, first, stay4)
    change_departure_date(
        db,
        int(first.id),
        start + timedelta(days=2),
        new_check_out_time="12:00",
        user_id=_uid(db),
    )
    db.refresh(first)
    credit = -_bal(db, first.id)
    assert credit > Decimal("0.001")
    pays_before = _payment_count(db)
    cash_before = sum(
        (Decimal(str(p.amount or 0)) for p in db.query(HotelBookingPayment).all()),
        Decimal("0"),
    )
    second = _booking(
        db,
        customer=customer,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=2),
        phone=phone,
        name="بوبكر",
    )
    db.refresh(first)
    db.refresh(second)
    db.refresh(customer)

    due = Decimal(str(second.accommodation_total or 0)).quantize(Decimal("0.001"))
    assert credit == due
    assert _bal(db, first.id) == Decimal("0.000")
    assert _bal(db, second.id) == Decimal("0.000")
    assert Decimal(str(customer.wallet_balance or 0)) == Decimal("0.000")
    assert _payment_count(db) == pays_before
    cash_after = sum(
        (Decimal(str(p.amount or 0)) for p in db.query(HotelBookingPayment).all()),
        Decimal("0"),
    )
    assert cash_after == cash_before
    assert rebalance_party_open_folios(db, first, user_id=_uid(db)) == Decimal("0")


def test_change_departure_rebalances_existing_unpaid_sibling(db) -> None:
    start = date.today() + timedelta(days=1)
    phone = "0912000111"
    customer = create_customer(db, phone=phone, name="نزيل شقتين", customer_type="INDIVIDUAL")
    first = _booking(
        db,
        customer=customer,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=4),
        phone=phone,
        name="نزيل شقتين",
    )
    _pay(db, first, Decimal(str(first.accommodation_total or 0)))
    second = _booking(
        db,
        customer=customer,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=2),
        phone=phone,
        name="نزيل شقتين",
    )
    assert _bal(db, second.id) > Decimal("0.001")

    change_departure_date(
        db,
        int(first.id),
        start + timedelta(days=2),
        new_check_out_time="12:00",
        user_id=_uid(db),
    )
    db.refresh(first)
    db.refresh(second)
    assert _bal(db, first.id) == Decimal("0.000")
    assert _bal(db, second.id) == Decimal("0.000")


def test_unrelated_guest_credit_is_not_moved(db) -> None:
    start = date.today() + timedelta(days=1)
    a = create_customer(db, phone="0912111001", name="أ", customer_type="INDIVIDUAL")
    b = create_customer(db, phone="0912111002", name="ب", customer_type="INDIVIDUAL")
    first = _booking(
        db,
        customer=a,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=4),
        phone=a.phone,
        name="أ",
    )
    _pay(db, first, Decimal(str(first.accommodation_total or 0)))
    change_departure_date(
        db,
        int(first.id),
        start + timedelta(days=2),
        new_check_out_time="12:00",
        user_id=_uid(db),
    )
    other = _booking(
        db,
        customer=b,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=2),
        phone=b.phone,
        name="ب",
    )
    credit_before = _bal(db, first.id)
    due_before = _bal(db, other.id)
    moved = rebalance_party_open_folios(db, first, user_id=_uid(db))
    assert moved == Decimal("0")
    assert _bal(db, first.id) == credit_before
    assert _bal(db, other.id) == due_before


def test_single_stay_shorten_keeps_credit_when_no_sibling_debt(db) -> None:
    start = date.today() + timedelta(days=1)
    customer = create_customer(
        db, phone="0912333444", name="نزيل واحد", customer_type="INDIVIDUAL"
    )
    first = _booking(
        db,
        customer=customer,
        room_pair=_room(db),
        check_in=start,
        check_out=start + timedelta(days=4),
        phone=customer.phone,
        name="نزيل واحد",
    )
    _pay(db, first, Decimal(str(first.accommodation_total or 0)))
    change_departure_date(
        db,
        int(first.id),
        start + timedelta(days=2),
        new_check_out_time="12:00",
        user_id=_uid(db),
    )
    db.refresh(first)
    db.refresh(customer)
    assert _bal(db, first.id) < Decimal("-0.001")
    assert Decimal(str(customer.wallet_balance or 0)) == Decimal("0.000")
    moved = rebalance_party_open_folios(db, first, user_id=_uid(db))
    assert moved == Decimal("0")
    assert _bal(db, first.id) < Decimal("-0.001")

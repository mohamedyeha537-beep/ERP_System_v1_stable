"""مديونية العميل في القائمة والتفاصيل = الفاتورة، لا مبلغ إنشاء الحجز."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_customer_debt_invoice_{uuid.uuid4().hex[:8]}.db"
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
from modules.customers.service import create_customer  # noqa: E402
from modules.customers.stats import customer_stats, customer_stats_map_for_list  # noqa: E402
from modules.hotel.booking_debts import bookings_list_pay_summaries  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelBookingDebt,
    HotelBookingDebtStatus,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.folio import build_folio  # noqa: E402
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402
from modules.sales.models import Sale, SaleStatus  # noqa: E402

Q = Decimal("0.001")


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    invalidate_hotel_nav_badges()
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


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Q)


def _company_stay(db):
    customer = create_customer(
        db,
        phone="0944609819",
        name="المشتريات العسكرية",
        customer_type="COMPANY",
        company_name="المشتريات العسكرية",
        business_domain="hotel",
    )
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("700"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"M-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"MIL-{uuid.uuid4().hex[:6]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.COMPANY,
        guest_name="المشتريات العسكرية",
        customer_id=int(customer.id),
        company_customer_id=int(customer.id),
        room_id=room.id,
        check_in=today - timedelta(days=2),
        check_out=today,
        adults=1,
        children=0,
        accommodation_total=Decimal("550.000"),
        nightly_rate=Decimal("275.000"),
        paid_amount=Decimal("0"),
        booking_status=BookingStatus.CHECKED_OUT,
        payment_status=BookingPaymentStatus.UNPAID,
    )
    db.add(booking)
    db.flush()
    db.add(
        Sale(
            status=SaleStatus.COMPLETED,
            total=Decimal("150.000"),
            customer_id=int(customer.id),
            booking_id=int(booking.id),
        )
    )
    db.flush()
    folio_due = _money(build_folio(db, int(booking.id)).balance)
    db.add(
        HotelBookingDebt(
            booking_id=int(booking.id),
            amount=Decimal("1000.000"),
            amount_remaining=folio_due,
            status=HotelBookingDebtStatus.OPEN,
            reason="دين شركة عند إنشاء الحجز",
        )
    )
    db.flush()
    db.refresh(customer)
    return customer, booking, folio_due


def test_list_and_detail_use_folio_not_original_amount(db) -> None:
    customer, _booking, folio_due = _company_stay(db)
    assert folio_due > Decimal("0")
    assert folio_due < Decimal("1000.000")

    single = customer_stats(db, customer)
    bulk = customer_stats_map_for_list(db, [customer])[int(customer.id)]

    assert _money(single.outstanding_debt) == folio_due
    assert _money(bulk.outstanding_debt) == folio_due
    assert _money(single.outstanding_debt) != Decimal("1000.000")
    assert _money(bulk.outstanding_debt) != Decimal("1150.000")


def test_standalone_restaurant_sale_still_counts(db) -> None:
    customer = create_customer(
        db,
        phone="0910000001",
        name="عميل مطعم",
        business_domain="restaurant",
    )
    db.add(
        Sale(
            status=SaleStatus.COMPLETED,
            total=Decimal("40.000"),
            customer_id=int(customer.id),
        )
    )
    db.flush()
    db.refresh(customer)
    single = customer_stats(db, customer)
    bulk = customer_stats_map_for_list(db, [customer])[int(customer.id)]
    assert _money(single.outstanding_debt) == Decimal("40.000")
    assert _money(bulk.outstanding_debt) == Decimal("40.000")


def test_paid_on_booking_is_not_counted_again_as_restaurant_debt(db) -> None:
    """وجبات الشقة المسدّدة من إيصالات الحجز لا تُجمع كذمة مطعم في القائمة."""
    customer = create_customer(
        db,
        phone="0915266773",
        name="شركة الاستثمار",
        customer_type="COMPANY",
        company_name="شركة الاستثمار",
        business_domain="hotel",
    )
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("1000"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"I-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"INV-{uuid.uuid4().hex[:6]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.COMPANY,
        guest_name="شركة الاستثمار",
        customer_id=int(customer.id),
        company_customer_id=int(customer.id),
        room_id=room.id,
        check_in=today - timedelta(days=2),
        check_out=today + timedelta(days=1),
        adults=1,
        children=0,
        accommodation_total=Decimal("1000.000"),
        nightly_rate=Decimal("500.000"),
        paid_amount=Decimal("1500.000"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.PARTIALLY_PAID,
    )
    db.add(booking)
    db.flush()
    db.add(
        Sale(
            status=SaleStatus.COMPLETED,
            total=Decimal("500.000"),
            customer_id=int(customer.id),
            booking_id=int(booking.id),
        )
    )
    db.flush()
    db.refresh(customer)
    folio_due = _money(build_folio(db, int(booking.id)).balance)
    single = customer_stats(db, customer)
    bulk = customer_stats_map_for_list(db, [customer])[int(customer.id)]
    assert folio_due <= Decimal("0.000")
    assert _money(single.outstanding_debt) == Decimal("0.000")
    assert _money(bulk.outstanding_debt) == Decimal("0.000")


def test_booking_list_due_follows_remaining_not_original_stay(db) -> None:
    _customer, booking, folio_due = _company_stay(db)
    summary = bookings_list_pay_summaries(db, [int(booking.id)])[int(booking.id)]
    assert _money(summary["due"]) == folio_due
    assert _money(summary["due"]) != Decimal("1000.000")

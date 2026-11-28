"""فواتير المغسلة/المطعم في حركة الحساب — لا رصيد نزيل وهمي عند تغطية الشركة."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_folio_laundry_ledger_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelAuditLog,
    HotelBooking,
    HotelBookingService,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.folio import build_account_ledger  # noqa: E402
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.sales.models import Sale, SaleSource, SaleStatus  # noqa: E402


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


def _make_booking(db) -> HotelBooking:
    rt = HotelRoomType(name_ar="ستوديو اختبار", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"T-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة اختبار",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"TST-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.COMPANY,
        guest_name="شركة اختبار",
        room_id=room.id,
        check_in=today,
        check_out=today + timedelta(days=2),
        adults=1,
        children=0,
        accommodation_total=Decimal("1180.000"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("1773.000"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.FULLY_PAID,
    )
    db.add(booking)
    db.flush()
    return booking


def _sale(db, booking_id: int, total: str) -> Sale:
    s = Sale(
        status=SaleStatus.COMPLETED,
        total=Decimal(total),
        source=SaleSource.POS,
        booking_id=int(booking_id),
    )
    db.add(s)
    db.flush()
    return s


def test_company_laundry_appears_as_debit_in_ledger(db) -> None:
    booking = _make_booking(db)
    laundry_sale = _sale(db, booking.id, "158.000")
    rest_sale = _sale(db, booking.id, "115.000")
    # مغسلة على حساب الشركة (كما في الاتفاقية) — كانت تُستثنى من الحركة
    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar=f"فاتورة مغسلة #{laundry_sale.id}",
            quantity=Decimal("1"),
            unit_price=Decimal("158.000"),
            line_total=Decimal("158.000"),
            sale_id=int(laundry_sale.id),
            charged_to_guest=False,
            service_code="LAUNDRY",
            folio_side="COMPANY",
            company_amount=Decimal("158.000"),
            guest_amount=Decimal("0"),
            created_at=datetime.now(timezone.utc),
        )
    )
    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar=f"فاتورة مطعم #{rest_sale.id}",
            quantity=Decimal("1"),
            unit_price=Decimal("115.000"),
            line_total=Decimal("115.000"),
            sale_id=int(rest_sale.id),
            charged_to_guest=True,
            service_code="POS_RESTAURANT",
            folio_side="GUEST",
            company_amount=Decimal("0"),
            guest_amount=Decimal("115.000"),
            created_at=datetime.now(timezone.utc),
        )
    )
    db.commit()

    movements, _gross, _ref = build_account_ledger(db, booking)
    labels = [m.label for m in movements if m.debit and m.debit > 0]
    assert any("مغسلة" in (lb or "") and str(laundry_sale.id) in (lb or "") for lb in labels)
    assert any("مطعم" in (lb or "") and str(rest_sale.id) in (lb or "") for lb in labels)
    laundry = next(m for m in movements if m.sale_id == laundry_sale.id)
    assert laundry.debit == Decimal("158.000")
    assert laundry.credit == Decimal("0") or not laundry.credit


def test_wallet_cover_with_laundry_does_not_create_fake_credit(db) -> None:
    """سيناريو الشاشة: إقامة + مطعم + مغسلة ثم خصم محفظة يغطي الكل → خالص لا رصيد وهمي."""
    booking = _make_booking(db)
    t0 = datetime.now(timezone.utc) - timedelta(minutes=10)
    t1 = datetime.now(timezone.utc) - timedelta(minutes=5)
    t2 = datetime.now(timezone.utc) - timedelta(minutes=3)
    t3 = datetime.now(timezone.utc) - timedelta(minutes=1)

    s1465 = _sale(db, booking.id, "115")
    s1466 = _sale(db, booking.id, "90")
    laundry_sales = [
        _sale(db, booking.id, "158"),
        _sale(db, booking.id, "120"),
        _sale(db, booking.id, "110"),
    ]

    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar=f"فاتورة مطعم #{s1465.id}",
            quantity=Decimal("1"),
            unit_price=Decimal("115"),
            line_total=Decimal("115"),
            sale_id=int(s1465.id),
            charged_to_guest=True,
            service_code="POS_RESTAURANT",
            created_at=t1,
        )
    )
    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar=f"فاتورة مطعم #{s1466.id}",
            quantity=Decimal("1"),
            unit_price=Decimal("90"),
            line_total=Decimal("90"),
            sale_id=int(s1466.id),
            charged_to_guest=True,
            service_code="POS_RESTAURANT",
            created_at=t1,
        )
    )
    for s, amt in zip(laundry_sales, ("158", "120", "110"), strict=True):
        db.add(
            HotelBookingService(
                booking_id=booking.id,
                name_ar=f"فاتورة مغسلة #{s.id}",
                quantity=Decimal("1"),
                unit_price=Decimal(amt),
                line_total=Decimal(amt),
                sale_id=int(s.id),
                charged_to_guest=False,
                service_code="LAUNDRY",
                folio_side="COMPANY",
                company_amount=Decimal(amt),
                guest_amount=Decimal("0"),
                created_at=t1 + timedelta(seconds=2),
            )
        )
    db.add(
        HotelAuditLog(
            entity_type="booking",
            entity_id=int(booking.id),
            action="wallet_credit_applied",
            new_value="1180.000",
            reason="خصم من محفظة العميل على الحجز — إقامة",
            created_at=t2,
        )
    )
    db.add(
        HotelAuditLog(
            entity_type="booking",
            entity_id=int(booking.id),
            action="wallet_credit_applied",
            new_value="593.000",
            reason="خصم من محفظة العميل على الحجز — مطعم ومغسلة",
            created_at=t3,
        )
    )
    db.commit()

    movements, _, _ = build_account_ledger(db, booking)
    final = movements[-1].running_balance if movements else Decimal("0")
    # 1180 + 115 + 90 + 158 + 120 + 110 - 1180 - 593 = 0
    assert final == Decimal("0"), f"expected settled, got running_balance={final}"
    laundry_ids = {m.sale_id for m in movements if m.sale_id in {s.id for s in laundry_sales}}
    assert laundry_ids == {s.id for s in laundry_sales}


def test_hotel_breakfast_excluded_from_guest_ledger(db) -> None:
    """إفطار مشمول (تكلفة فندق) لا يظهر في حركة الحساب ولا يحرّك رصيد النزيل."""
    from modules.hotel.folio import list_booking_breakfast_hotel_costs

    booking = _make_booking(db)
    bf1 = _sale(db, booking.id, "40.000")
    bf2 = _sale(db, booking.id, "20.000")
    guest_meal = _sale(db, booking.id, "115.000")
    for sale, amt in ((bf1, "40.000"), (bf2, "20.000")):
        db.add(
            HotelBookingService(
                booking_id=booking.id,
                name_ar=f"فاتورة مطعم #{sale.id}",
                quantity=Decimal("1"),
                unit_price=Decimal(amt),
                line_total=Decimal(amt),
                sale_id=int(sale.id),
                charged_to_guest=False,
                service_code="POS_RESTAURANT",
                folio_side="HOTEL",
                company_amount=Decimal("0"),
                guest_amount=Decimal("0"),
                notes=f"تكلفة إفطار فندق · فاتورة #{sale.id} (غير على النزيل)",
                created_at=datetime.now(timezone.utc),
            )
        )
    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar=f"فاتورة مطعم #{guest_meal.id}",
            quantity=Decimal("1"),
            unit_price=Decimal("115.000"),
            line_total=Decimal("115.000"),
            sale_id=int(guest_meal.id),
            charged_to_guest=True,
            service_code="POS_RESTAURANT",
            folio_side="GUEST",
            company_amount=Decimal("0"),
            guest_amount=Decimal("115.000"),
            created_at=datetime.now(timezone.utc),
        )
    )
    db.commit()

    movements, _, _ = build_account_ledger(db, booking)
    sale_ids = {m.sale_id for m in movements if m.sale_id}
    assert bf1.id not in sale_ids
    assert bf2.id not in sale_ids
    assert guest_meal.id in sale_ids

    bf_rows, bf_total = list_booking_breakfast_hotel_costs(db, booking)
    assert {r.sale_id for r in bf_rows} == {bf1.id, bf2.id}
    assert bf_total == Decimal("60.000")


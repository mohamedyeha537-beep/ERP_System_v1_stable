"""مستحق النزيل لا يشمل تكلفة الفندق، ويستخدم المتبقي الفعلي لفاتورة الضيف."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_guest_liability_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_debts import bookings_list_pay_summaries  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    RecordKind,
)
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.bookings_report import hotel_open_balances  # noqa: E402
from modules.hotel.dashboard import build_room_dashboard  # noqa: E402
from modules.hotel.departure_settlement import preview_departure_settlement  # noqa: E402
from modules.hotel.folio import build_guest_account  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType, RoomCharge  # noqa: E402
from modules.hotel.settle_index import load_settle_index  # noqa: E402
from modules.payments.models import SalePayment  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleStatus  # noqa: E402

Q = Decimal("0.001")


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


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Q)


def _stay(db, *, accommodation: str, paid: str, payment_status: BookingPaymentStatus):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
        property_id=1,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل اختبار المستحق",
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
    booking.booking_status = BookingStatus.CHECKED_IN
    booking.payment_status = payment_status
    booking.accommodation_total = Decimal(accommodation)
    booking.discount_amount = Decimal("0")
    booking.paid_amount = Decimal(paid)
    db.flush()
    return booking, room, uid


def _charge(
    db,
    *,
    booking,
    room,
    user_id: int,
    total: str,
    folio_side: str,
    service_code: str,
    paid: str = "0",
    guest_amount=None,
    company_amount=None,
):
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal(total),
        booking_id=int(booking.id),
        created_by_id=user_id,
    )
    db.add(sale)
    db.flush()
    if Decimal(paid) > 0:
        methods = ensure_hotel_reception_payment_methods(db)
        db.add(
            SalePayment(
                sale_id=int(sale.id),
                payment_method_id=int(methods["CASH"].id),
                amount=Decimal(paid),
            )
        )
        db.flush()
    rc = RoomCharge(
        sale_id=int(sale.id),
        room_id=int(room.id),
        booking_id=int(booking.id),
        is_settled=False,
        service_code=service_code,
        folio_side=folio_side,
        guest_amount=guest_amount,
        company_amount=company_amount,
        guest_name_snapshot=booking.guest_name,
    )
    db.add(rc)
    db.flush()
    return rc


def _card(db, booking_id: int):
    cards, _counts = build_room_dashboard(db, day=date.today(), property_id=1)
    return next(c for c in cards if c.booking_id == int(booking_id))


def test_hotel_breakfast_is_not_guest_debt(db):
    """حالة الإنتاج: إقامة 2340 مدفوعة + إفطار فندق 20 غير مسوّى."""
    booking, room, uid = _stay(
        db,
        accommodation="2340",
        paid="2340",
        payment_status=BookingPaymentStatus.FULLY_PAID,
    )
    rc = _charge(
        db,
        booking=booking,
        room=room,
        user_id=uid,
        total="20",
        folio_side="HOTEL",
        service_code="BREAKFAST",
        guest_amount=Decimal("0"),
        company_amount=Decimal("0"),
    )

    summary = bookings_list_pay_summaries(db, [int(booking.id)])[int(booking.id)]
    assert _money(summary["due"]) == Decimal("0.000")

    card = _card(db, booking.id)
    assert _money(card.balance_due) == Decimal("0.000")
    assert card.pay_status == "paid"

    assert _money(build_guest_account(db, int(booking.id)).amount_due) == Decimal("0.000")
    assert _money(
        preview_departure_settlement(db, booking).balance_due
    ) == Decimal("0.000")

    rows, _summary = hotel_open_balances(db)
    assert int(booking.id) not in {int(r.booking_id) for r in rows}

    db.refresh(rc)
    assert rc.is_settled is False
    charges_by_room, _guests, _unlinked, _unlinked_total = load_settle_index(db)
    listed = [c.charge_id for c in charges_by_room.get(int(room.id), [])]
    assert int(rc.id) in listed


def test_guest_charge_fully_paid_is_not_dashboard_debt(db):
    booking, room, uid = _stay(
        db,
        accommodation="0",
        paid="0",
        payment_status=BookingPaymentStatus.UNPAID,
    )
    _charge(
        db,
        booking=booking,
        room=room,
        user_id=uid,
        total="20",
        paid="20",
        folio_side="GUEST",
        service_code="POS",
    )
    summary = bookings_list_pay_summaries(db, [int(booking.id)])[int(booking.id)]
    assert _money(summary["due"]) == Decimal("0.000")
    assert _money(_card(db, booking.id).balance_due) == Decimal("0.000")


def test_guest_charge_partial_payment_uses_outstanding(db):
    booking, room, uid = _stay(
        db,
        accommodation="0",
        paid="0",
        payment_status=BookingPaymentStatus.UNPAID,
    )
    _charge(
        db,
        booking=booking,
        room=room,
        user_id=uid,
        total="20",
        paid="5",
        folio_side="GUEST",
        service_code="POS",
    )
    summary = bookings_list_pay_summaries(db, [int(booking.id)])[int(booking.id)]
    assert _money(summary["due"]) == Decimal("15.000")
    assert _money(_card(db, booking.id).balance_due) == Decimal("15.000")
    assert _money(build_guest_account(db, int(booking.id)).amount_due) == Decimal("15.000")


def test_quotation_is_not_an_open_debt(db):
    """عرض السعر ليس ديناً مستحقاً حتى يُحوَّل إلى حجز."""
    quote, _room, _uid = _stay(
        db,
        accommodation="13720",
        paid="0",
        payment_status=BookingPaymentStatus.UNPAID,
    )
    quote.record_kind = RecordKind.QUOTATION
    quote.booking_status = BookingStatus.PENDING
    db.flush()

    real, _room2, _uid2 = _stay(
        db,
        accommodation="32",
        paid="0",
        payment_status=BookingPaymentStatus.UNPAID,
    )
    real.booking_status = BookingStatus.CHECKED_IN
    db.flush()

    rows, summary = hotel_open_balances(db)
    ids = {int(r.booking_id) for r in rows}
    assert int(quote.id) not in ids
    assert int(real.id) in ids
    assert summary.booking_count == len(rows)

    # حتى لو بقي في الملخص العام، مستحق العرض = 0
    pay = bookings_list_pay_summaries(db, [int(quote.id), int(real.id)])
    assert int(quote.id) not in pay
    assert _money(pay[int(real.id)]["due"]) == Decimal("32.000")

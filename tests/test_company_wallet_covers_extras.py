"""محفظة الشركة تغطي مطعم/مغسلة على حجوزات الشركة بعد فصل الحسابات."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_company_wallet_extras_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    auto_cover_booking_wallets,
    create_booking,
    record_payment,
    repair_auto_wallet_covering_guest_folio,
)
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from modules.hotel.company_cost_categories import company_covers_extras  # noqa: E402
from modules.hotel.folio import (  # noqa: E402
    build_folio,
    clear_folio_cache,
    folio_party_wallet_due,
)
from modules.hotel.models import HotelRoom, HotelRoomType, RoomCharge  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleStatus  # noqa: E402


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


def _company_booking_with_stale_pos(db, *, covered: list[str]):
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"C{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    company = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="شركة استثمار اختبار",
        company_name="شركة استثمار اختبار",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("5000.000"),
        is_active=True,
    )
    db.add(company)
    db.flush()
    today = date.today()
    # الوصول أمس حتى تقع فاتورة UTC ضمن نافذة الإقامة (تفادي فشل قرب منتصف الليل)
    booking = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name=company.company_name,
        guest_phone=company.phone,
        guest_email=None,
        check_in=today - timedelta(days=1),
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        customer_id=None,
        company_customer_id=int(company.id),
        company_name=company.company_name,
        booking_payer="COMPANY",
        stay_payer="COMPANY",
        extras_payer="COMPANY",
        company_covered_codes=covered,
        user_id=None,
        notify_created=False,
        auto_confirm=True,
    )
    # سداد الإقامة من المحفظة يدوياً عبر paid_amount لتبسيط السيناريو
    stay_net = Decimal(str(booking.accommodation_total or 0)) - Decimal(
        str(booking.discount_amount or 0)
    )
    booking.paid_amount = stay_net
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal("50.000"),
        booking_id=int(booking.id),
    )
    db.add(sale)
    db.flush()
    # لقطة قديمة خاطئة: المطعم على النزيل رغم تغطية الشركة
    rc = RoomCharge(
        sale_id=int(sale.id),
        room_id=int(room.id),
        booking_id=int(booking.id),
        note="مطعم",
        is_settled=False,
        service_code="POS_RESTAURANT",
        folio_side="GUEST",
        company_amount=Decimal("0"),
        guest_amount=Decimal("50.000"),
    )
    db.add(rc)
    db.flush()
    clear_folio_cache(db)
    return booking, company


def test_company_covers_extras_helper():
    b = SimpleNamespace(
        extras_payer="GUEST",
        company_covered_codes='["ACCOMMODATION","MEALS","LAUNDRY"]',
    )
    assert company_covers_extras(b) is True
    b2 = SimpleNamespace(extras_payer="GUEST", company_covered_codes='["ACCOMMODATION"]')
    assert company_covers_extras(b2) is False


def test_folio_reallocates_stale_pos_to_company(db):
    booking, _company = _company_booking_with_stale_pos(
        db, covered=["ACCOMMODATION", "MEALS", "LAUNDRY", "DAMAGES"]
    )
    folio = build_folio(db, int(booking.id))
    assert Decimal(str(folio.pos_charges or 0)) >= Decimal("50")
    assert Decimal(str(folio.company_total or 0)) >= Decimal("50")
    # المتبقي على الشركة يشمل المطعم
    due = folio_party_wallet_due(db, booking, party="COMPANY")
    assert due >= Decimal("49.999")


def test_auto_cover_company_wallet_clears_restaurant(db):
    booking, company = _company_booking_with_stale_pos(
        db, covered=["ACCOMMODATION", "MEALS", "LAUNDRY", "DAMAGES"]
    )
    assert repair_auto_wallet_covering_guest_folio(db, booking) == Decimal("0")
    applied = auto_cover_booking_wallets(db, booking, user_id=None)
    assert applied >= Decimal("49.999")
    db.refresh(company)
    clear_folio_cache(db)
    folio = build_folio(db, int(booking.id))
    assert Decimal(str(folio.balance or 0)) <= Decimal("0.001")
    assert Decimal(str(company.wallet_balance)) <= Decimal("4950.001")


def test_company_wallet_covers_dues_across_all_rooms(db):
    """شركة بحجز شقتين: رصيد واحد يغطي مستحقات كل الشقق عند القيد على واحدة."""
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    rooms = []
    for _ in range(2):
        room = HotelRoom(
            number=f"M{uuid.uuid4().hex[:5]}",
            room_type_id=int(rt.id),
            is_active=True,
        )
        db.add(room)
        db.flush()
        rooms.append(room)
    company = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="شركة متعددة الشقق",
        company_name="شركة متعددة الشقق",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("10000.000"),
        is_active=True,
    )
    db.add(company)
    db.flush()
    today = date.today()
    bookings = []
    for room in rooms:
        b = create_booking(
            db,
            guest_type=GuestType.COMPANY,
            guest_name=company.company_name,
            guest_phone=company.phone,
            guest_email=None,
            check_in=today - timedelta(days=1),
            check_out=today + timedelta(days=2),
            room_type_id=int(rt.id),
            room_id=int(room.id),
            adults=1,
            children=0,
            customer_id=None,
            company_customer_id=int(company.id),
            company_name=company.company_name,
            booking_payer="COMPANY",
            stay_payer="COMPANY",
            extras_payer="COMPANY",
            company_covered_codes=["ACCOMMODATION", "MEALS", "LAUNDRY", "DAMAGES"],
            user_id=None,
            notify_created=False,
            auto_confirm=True,
        )
        stay_net = Decimal(str(b.accommodation_total or 0)) - Decimal(
            str(b.discount_amount or 0)
        )
        b.paid_amount = stay_net
        bookings.append(b)

    # مستحق مطعم على الشقة الثانية فقط — الخصم من الحجز الأول يجب أن يغطيه أيضاً
    sale = Sale(
        context_type=SaleContext.ROOM,
        status=SaleStatus.COMPLETED,
        total=Decimal("80.000"),
        booking_id=int(bookings[1].id),
    )
    db.add(sale)
    db.flush()
    db.add(
        RoomCharge(
            sale_id=int(sale.id),
            room_id=int(rooms[1].id),
            booking_id=int(bookings[1].id),
            note="مطعم شقة أخرى",
            is_settled=False,
            service_code="POS_RESTAURANT",
            folio_side="COMPANY",
            company_amount=Decimal("80.000"),
            guest_amount=Decimal("0"),
        )
    )
    db.flush()
    clear_folio_cache(db)

    due_other = folio_party_wallet_due(db, bookings[1], party="COMPANY")
    assert due_other >= Decimal("79.999")

    applied = auto_cover_booking_wallets(db, bookings[0], user_id=None)
    assert applied >= Decimal("79.999")
    db.refresh(company)
    clear_folio_cache(db)
    assert folio_party_wallet_due(db, bookings[1], party="COMPANY") <= Decimal("0.001")
    assert Decimal(str(company.wallet_balance)) <= Decimal("9920.001")


def test_company_wallet_pays_guest_bearer_and_deposit_is_not_copied(db):
    """إيداع واحد يدخل محفظة الشركة، وتسحب منه كل الشقق حتى لو الدفع على النزيل."""
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    rooms = []
    for _ in range(2):
        room = HotelRoom(
            number=f"G{uuid.uuid4().hex[:5]}",
            room_type_id=int(rt.id),
            is_active=True,
        )
        db.add(room)
        db.flush()
        rooms.append(room)
    company = Customer(
        phone=f"092{uuid.uuid4().hex[:7]}",
        name="شركة المحفظة الواحدة",
        company_name="شركة المحفظة الواحدة",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add(company)
    db.flush()
    today = date.today()
    bookings = []
    for room in rooms:
        b = create_booking(
            db,
            guest_type=GuestType.COMPANY,
            guest_name=company.company_name,
            guest_phone=company.phone,
            guest_email=None,
            check_in=today,
            check_out=today + timedelta(days=1),
            room_type_id=int(rt.id),
            room_id=int(room.id),
            adults=1,
            children=0,
            customer_id=None,
            company_customer_id=int(company.id),
            company_name=company.company_name,
            booking_payer="GUEST",
            stay_payer="GUEST",
            extras_payer="GUEST",
            company_covered_codes=[],
            user_id=None,
            notify_created=False,
            auto_confirm=False,
        )
        bookings.append(b)
    stay = Decimal(str(bookings[0].accommodation_total or 0)).quantize(Decimal("0.001"))
    assert stay > Decimal("0")
    clear_folio_cache(db)
    assert folio_party_wallet_due(db, bookings[0], party="COMPANY") == stay

    uid = int(db.query(User).filter(User.username == "admin").one().id)
    recv = ensure_hotel_reception_payment_methods(db)
    deposit = (stay + Decimal("40.000")).quantize(Decimal("0.001"))
    record_payment(
        db,
        int(bookings[0].id),
        amount=deposit,
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    db.refresh(company)
    db.refresh(bookings[0])
    db.refresh(bookings[1])
    clear_folio_cache(db)
    assert Decimal(str(bookings[0].paid_amount or 0)) == stay
    assert Decimal(str(bookings[1].paid_amount or 0)) == Decimal("40.000")
    assert Decimal(str(company.wallet_balance or 0)) == Decimal("0")
    assert folio_party_wallet_due(db, bookings[0], party="COMPANY") <= Decimal("0.001")
    assert folio_party_wallet_due(db, bookings[1], party="COMPANY") == (
        stay - Decimal("40.000")
    ).quantize(Decimal("0.001"))

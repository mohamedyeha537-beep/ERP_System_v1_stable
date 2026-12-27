"""فاتورة شركة مجمّعة تجمع حجوزات متعددة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_company_inv_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.customers.models import Customer, CustomerType  # noqa: E402
from modules.hotel.booking_models import GuestType, HotelBookingGuest  # noqa: E402
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.company_invoice import (  # noqa: E402
    build_company_consolidated_invoice,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402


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


def test_company_consolidated_invoice_sums_bookings(db):
    company = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="شركة فاتورة مجمعة",
        company_name="شركة فاتورة مجمعة",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add(company)
    db.flush()
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    rooms = []
    for i in range(2):
        room = HotelRoom(
            number=f"CI{uuid.uuid4().hex[:4]}{i}",
            room_type_id=int(rt.id),
            is_active=True,
        )
        db.add(room)
        rooms.append(room)
    db.flush()
    today = date.today()
    for i, room in enumerate(rooms):
        b = create_booking(
            db,
            guest_type=GuestType.COMPANY,
            guest_name=company.company_name,
            guest_phone=company.phone,
            guest_email=None,
            check_in=today,
            check_out=today + timedelta(days=2),
            room_type_id=int(rt.id),
            room_id=int(room.id),
            adults=1,
            children=0,
            company_customer_id=int(company.id),
            company_name=company.company_name,
            booking_payer="COMPANY",
            stay_payer="COMPANY",
            extras_payer="COMPANY",
            user_id=None,
            notify_created=False,
            auto_confirm=True,
        )
        db.add(
            HotelBookingGuest(
                booking_id=int(b.id),
                full_name=f"نزيل الشقة {i + 1}",
                is_primary=True,
            )
        )
        stay = Decimal(str(b.accommodation_total or 0)) - Decimal(
            str(b.discount_amount or 0)
        )
        b.paid_amount = stay
    db.flush()

    inv = build_company_consolidated_invoice(
        db,
        int(company.id),
        company_name=company.company_name or "",
        booking_ids=None,
    )
    assert inv.booking_count == 2
    assert inv.grand_total >= Decimal("199.999")
    assert {block.guest_name for block in inv.blocks} == {"نزيل الشقة 1", "نزيل الشقة 2"}
    assert all(block.room_number for block in inv.blocks)


def test_invoice_occupant_skips_company_name():
    from types import SimpleNamespace

    from modules.hotel.booking_service import invoice_occupant_label

    company_stay = SimpleNamespace(
        company_name="شركة المشتريات",
        guest_name="شركة المشتريات",
        guests=[SimpleNamespace(full_name="أحمد علي")],
    )
    assert invoice_occupant_label(company_stay) == "أحمد علي"
    missing = SimpleNamespace(
        company_name="شركة المشتريات",
        guest_name="شركة المشتريات",
        guests=[],
    )
    assert invoice_occupant_label(missing) == "—"
    person = SimpleNamespace(company_name="", guest_name="سارة", guests=[])
    assert invoice_occupant_label(person) == "سارة"


def test_accommodation_scope_excludes_pos_from_totals():
    from modules.hotel.company_invoice import _block_from_folio_scope
    from modules.hotel.folio import FolioLine, FolioSummary

    folio = FolioSummary(
        accommodation=Decimal("1000.000"),
        pos_charges=Decimal("50.000"),
        services=Decimal("0"),
        discount=Decimal("0"),
        paid=Decimal("800.000"),
        total=Decimal("1050.000"),
        balance=Decimal("250.000"),
        lines=[
            FolioLine(kind="accommodation", description="إقامة", amount=Decimal("1000.000")),
            FolioLine(kind="pos", description="مطعم", amount=Decimal("50.000")),
        ],
    )
    lines, acc, svc, pos, disc, total, paid, bal = _block_from_folio_scope(
        folio, charges_scope="accommodation"
    )
    assert [ln.kind for ln in lines] == ["accommodation"]
    assert acc == Decimal("1000.000")
    assert svc == Decimal("0.000")
    assert pos == Decimal("0.000")
    assert total == Decimal("1000.000")
    assert paid == Decimal("800.000")
    assert bal == Decimal("200.000")
    assert disc == Decimal("0")


def _sample_mixed_folio() -> "FolioSummary":
    from modules.hotel.folio import FolioLine, FolioSummary

    return FolioSummary(
        accommodation=Decimal("1000.000"),
        pos_charges=Decimal("80.000"),
        services=Decimal("40.000"),
        discount=Decimal("0"),
        paid=Decimal("1100.000"),
        total=Decimal("1120.000"),
        balance=Decimal("20.000"),
        lines=[
            FolioLine(kind="accommodation", description="إقامة", amount=Decimal("1000.000")),
            FolioLine(kind="pos", description="مطعم", amount=Decimal("80.000")),
            FolioLine(kind="laundry", description="مغسلة", amount=Decimal("25.000")),
            FolioLine(kind="service", description="خدمة", amount=Decimal("15.000")),
        ],
    )


def test_pos_laundry_scope_excludes_stay_and_service():
    from modules.hotel.company_invoice import _block_from_folio_scope

    folio = _sample_mixed_folio()
    lines, acc, svc, pos, disc, total, paid, bal = _block_from_folio_scope(
        folio, charges_scope="pos_laundry"
    )
    assert sorted(ln.kind for ln in lines) == ["laundry", "pos"]
    assert acc == Decimal("0.000")
    assert pos == Decimal("80.000")
    assert total == Decimal("105.000")
    # المدفوع بعد تغطية الإقامة (1100 - 1000 = 100) يُخصَّص للبنود المختارة
    assert paid == Decimal("100.000")
    assert bal == Decimal("5.000")


def test_extras_scope_excludes_accommodation():
    from modules.hotel.company_invoice import _block_from_folio_scope

    folio = _sample_mixed_folio()
    lines, acc, svc, pos, disc, total, paid, bal = _block_from_folio_scope(
        folio, charges_scope="extras"
    )
    assert "accommodation" not in {ln.kind for ln in lines}
    assert acc == Decimal("0.000")
    assert total == Decimal("120.000")
    assert paid == Decimal("100.000")
    assert bal == Decimal("20.000")


def test_normalize_charges_scope_aliases():
    from modules.hotel.company_invoice import normalize_charges_scope

    assert normalize_charges_scope("stay_only") == "accommodation"
    assert normalize_charges_scope("restaurant_laundry") == "pos_laundry"
    assert normalize_charges_scope("meals") == "pos"
    assert normalize_charges_scope("wash") == "laundry"
    assert normalize_charges_scope("without_accommodation") == "extras"
    assert normalize_charges_scope("") == "all"


def test_resolve_filters_date_mode_intersects_selected_bookings():
    """الفترة + الحجوزات المحدّدة معاً (لا يُلغى أحدهما الآخر)."""
    from modules.hotel.company_invoice import resolve_party_invoice_filters

    day = date(2026, 12, 16)
    resolved = resolve_party_invoice_filters(
        "date",
        date_from=day,
        date_to=day,
        booking_ids=[10, 20, 30],
        stay_night=None,
    )
    assert resolved.filter_mode == "date"
    assert resolved.date_from == day
    assert resolved.date_to == day
    assert resolved.booking_ids == [10, 20, 30]
    assert resolved.stay_night is None


def test_resolve_filters_day_mode_single_day_with_selection():
    from modules.hotel.company_invoice import resolve_party_invoice_filters

    day = date(2026, 12, 16)
    resolved = resolve_party_invoice_filters(
        "day",
        date_from=day,
        date_to=None,
        booking_ids=[404, 301],
        stay_night=None,
    )
    assert resolved.filter_mode == "day"
    assert resolved.date_from == day
    assert resolved.date_to == day
    assert resolved.booking_ids == [301, 404]
    assert resolved.stay_night is None


def test_resolve_filters_night_mode_multi_booking_stay_night():
    """فاتورة يوم واحد مجمّعة: night + عدة حجوزات."""
    from modules.hotel.company_invoice import resolve_party_invoice_filters

    night = date(2026, 12, 16)
    resolved = resolve_party_invoice_filters(
        "night",
        date_from=None,
        date_to=None,
        booking_ids=[1, 2, 3],
        stay_night=night,
    )
    assert resolved.filter_mode == "night"
    assert resolved.stay_night == night
    assert resolved.date_from == night
    assert resolved.date_to == night
    assert resolved.booking_ids == [1, 2, 3]


def test_resolve_filters_booking_mode_ignores_dates_without_night():
    from modules.hotel.company_invoice import resolve_party_invoice_filters

    resolved = resolve_party_invoice_filters(
        "booking",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 1, 31),
        booking_ids=[5],
        stay_night=None,
    )
    assert resolved.filter_mode == "booking"
    assert resolved.booking_ids == [5]
    assert resolved.date_from is None
    assert resolved.date_to is None
    assert resolved.stay_night is None

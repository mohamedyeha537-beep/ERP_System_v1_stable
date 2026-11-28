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

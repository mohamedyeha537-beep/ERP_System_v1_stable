"""شحن محفظة الشركة يخصم تلقائياً ديون حجوزاتها، حتى إن وُجد حساب مكرر بنفس الاسم."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_wallet_topup_settle_{uuid.uuid4().hex[:8]}.db"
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
from modules.customers.service import ensure_company_customer  # noqa: E402
from modules.customers.wallet_topup import topup_customer_wallet_with_receipt  # noqa: E402
from modules.hotel.booking_debts import list_open_debts  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.folio import build_guest_account, clear_folio_cache  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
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


def _phone(prefix: str = "091") -> str:
    return f"{prefix}{uuid.uuid4().int % 10_000_000:07d}"[:10]


def _admin_id(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _room(db) -> tuple[HotelRoomType, HotelRoom]:
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"W{uuid.uuid4().hex[:5]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    return rt, room


def _company(db, *, name: str, phone: str) -> Customer:
    c = Customer(
        phone=phone,
        name=name,
        company_name=name,
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("0.000"),
        is_active=True,
        allow_company_credit=True,
        company_credit_limit=Decimal("50000.000"),
    )
    db.add(c)
    db.flush()
    return c


def _company_booking(db, company: Customer):
    rt, room = _room(db)
    today = date.today()
    booking = create_booking(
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
        customer_id=int(company.id),
        company_customer_id=int(company.id),
        company_name=company.company_name,
        company_contact_phone=company.phone,
        booking_payer="COMPANY",
        stay_payer="COMPANY",
        extras_payer="COMPANY",
        user_id=None,
        notify_created=False,
        auto_confirm=True,
    )
    db.flush()
    return booking


def _cash_topup(db, customer_id: int, amount: Decimal) -> None:
    recv = ensure_hotel_reception_payment_methods(db)
    cash_pm = recv["CASH"]
    topup_customer_wallet_with_receipt(
        db,
        customer_id=int(customer_id),
        amount=amount,
        payment_method_id=int(cash_pm.id),
        user_id=_admin_id(db),
        note="اختبار تسوية تلقائية",
    )


def test_company_wallet_topup_settles_booking_due(db) -> None:
    company = _company(db, name="شركة تسوية مباشرة", phone=_phone("092"))
    booking = _company_booking(db, company)
    clear_folio_cache(db)
    due_before = build_guest_account(db, int(booking.id)).amount_due
    assert due_before > Decimal("0.0005")

    _cash_topup(db, int(company.id), due_before)
    db.refresh(company)
    db.refresh(booking)
    clear_folio_cache(db)
    due_after = build_guest_account(db, int(booking.id)).amount_due
    assert due_after <= Decimal("0.0005")
    assert Decimal(str(company.wallet_balance or 0)) <= Decimal("0.0005")
    open_debts = [
        d
        for d in list_open_debts(db, booking_id=int(booking.id))
        if Decimal(str(d.amount_remaining or d.amount or 0)) > Decimal("0.0005")
    ]
    assert open_debts == []


def test_topup_duplicate_same_name_company_settles_original_bookings(db) -> None:
    name = "مصرف التجارة والتنمية اختبار"
    original = _company(db, name=name, phone=_phone("092"))
    duplicate = _company(db, name=name, phone=_phone("091"))
    booking = _company_booking(db, original)
    clear_folio_cache(db)
    due_before = build_guest_account(db, int(booking.id)).amount_due
    assert due_before > Decimal("0.0005")

    _cash_topup(db, int(duplicate.id), due_before)
    db.refresh(original)
    db.refresh(duplicate)
    db.refresh(booking)
    clear_folio_cache(db)
    due_after = build_guest_account(db, int(booking.id)).amount_due
    assert due_after <= Decimal("0.0005")
    leftover = Decimal(str(original.wallet_balance or 0)) + Decimal(
        str(duplicate.wallet_balance or 0)
    )
    assert leftover <= Decimal("0.0005")


def test_ensure_company_customer_reuses_same_name_with_other_phone(db) -> None:
    name = "شركة هاتف بديل"
    existing = _company(db, name=name, phone=_phone("092"))
    reused = ensure_company_customer(
        db,
        company_name=name,
        phone=_phone("091"),
    )
    assert int(reused.id) == int(existing.id)
    others = (
        db.query(Customer)
        .filter(
            Customer.customer_type == CustomerType.COMPANY,
            Customer.company_name == name,
            Customer.is_active.is_(True),
        )
        .all()
    )
    assert len(others) == 1

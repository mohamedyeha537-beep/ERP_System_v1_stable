"""فاتورة الفترة المجمّعة تقتصر على التواريخ المحددة ولا تمدّ يوم المغادرة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_stay_period_inv_{uuid.uuid4().hex[:8]}.db"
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
from modules.hotel.company_invoice import build_party_consolidated_invoice  # noqa: E402
from modules.hotel.folio import FolioLine, FolioSummary  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.stay_period_invoice import (  # noqa: E402
    apply_period_folio,
    clip_stay_nights_to_period,
)

Q = Decimal("0.001")


def _booking(**kwargs):
    base = dict(
        check_in=date(2026, 12, 12),
        check_out=date(2026, 12, 16),
        first_chargeable_night=date(2026, 12, 12),
        nightly_rate=Decimal("490.000"),
        stay_rate_slices='[{"nights": 4, "rate": "490.000"}]',
        accommodation_total=Decimal("1960.000"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("1960.000"),
        nights=4,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _folio(*, acc: str, paid: str, extra: Decimal = Decimal("0")) -> FolioSummary:
    accommodation = Decimal(acc)
    paid_amt = Decimal(paid)
    total = accommodation + extra
    lines = [
        FolioLine(
            kind="accommodation",
            description="إقامة 4 ليلة",
            amount=accommodation,
            folio_side="COMPANY",
        )
    ]
    if extra:
        lines.append(
            FolioLine(kind="pos", description="فاتورة مطعم", amount=extra, folio_side="COMPANY")
        )
    return FolioSummary(
        accommodation=accommodation,
        pos_charges=extra,
        services=Decimal("0"),
        discount=Decimal("0"),
        paid=paid_amt,
        total=total,
        balance=total - paid_amt,
        lines=lines,
    )


def test_clip_stay_12_to_16_against_period_12_to_15_is_three_nights():
    booking = _booking()
    clipped = clip_stay_nights_to_period(
        booking, date_from=date(2026, 12, 12), date_to=date(2026, 12, 15)
    )
    assert clipped == (date(2026, 12, 12), date(2026, 12, 15), 3)


def test_period_folio_12_to_15_is_three_nights_and_keeps_actual_paid():
    booking = _booking()
    folio = _folio(acc="1960.000", paid="1770.000", extra=Decimal("21.000"))
    period = apply_period_folio(
        folio,
        booking,
        date_from=date(2026, 12, 12),
        date_to=date(2026, 12, 15),
    )
    assert period.accommodation == Decimal("1470.000")
    assert period.paid == Decimal("1770.000")
    assert "3 ليلة" in period.lines[0].description
    assert "2026-12-15" in period.lines[0].description
    assert "2026-12-16" not in period.lines[0].description
    assert folio.accommodation == Decimal("1960.000")
    assert folio.paid == Decimal("1770.000")
    assert folio.total == Decimal("1981.000")


def test_period_folio_drops_nights_before_from_date():
    booking = _booking(
        check_in=date(2026, 12, 11),
        first_chargeable_night=date(2026, 12, 11),
        stay_rate_slices='[{"nights": 5, "rate": "490.000"}]',
        accommodation_total=Decimal("2450.000"),
        nights=5,
    )
    folio = _folio(acc="2450.000", paid="1770.000")
    period = apply_period_folio(
        folio,
        booking,
        date_from=date(2026, 12, 12),
        date_to=date(2026, 12, 15),
    )
    assert period.accommodation == Decimal("1470.000")
    assert period.paid == Decimal("1770.000")
    assert period.total == Decimal("1470.000")


def test_period_keeps_checkout_day_extra_and_drops_next_day_extra(monkeypatch):
    booking = _booking()
    folio = _folio(acc="1960.000", paid="1770.000", extra=Decimal("21.000"))
    folio.lines.append(
        FolioLine(
            kind="pos",
            description="فاتورة مطعم يوم 16",
            amount=Decimal("30.000"),
            folio_side="COMPANY",
        )
    )
    folio.pos_charges = Decimal("51.000")
    folio.total = Decimal("2011.000")

    def fake_day(_db, line):
        if "16" in str(line.description):
            return date(2026, 12, 16)
        return date(2026, 12, 15)

    monkeypatch.setattr(
        "modules.hotel.stay_period_invoice._extra_line_day", fake_day
    )
    period = apply_period_folio(
        folio,
        booking,
        date_from=date(2026, 12, 12),
        date_to=date(2026, 12, 15),
        db=object(),
    )
    descriptions = [ln.description for ln in period.lines]
    assert "فاتورة مطعم" in descriptions
    assert "فاتورة مطعم يوم 16" not in descriptions
    assert period.pos_charges == Decimal("21.000")
    assert period.paid == Decimal("1770.000")


def test_period_folio_excludes_night_15_and_16_when_stay_continues():
    booking = _booking(
        check_out=date(2026, 12, 17),
        stay_rate_slices='[{"nights": 5, "rate": "490.000"}]',
        accommodation_total=Decimal("2450.000"),
        nights=5,
    )
    folio = _folio(acc="2450.000", paid="0")
    period = apply_period_folio(
        folio,
        booking,
        date_from=date(2026, 12, 12),
        date_to=date(2026, 12, 15),
    )
    assert period.accommodation == Decimal("1470.000")
    clipped = clip_stay_nights_to_period(
        booking, date_from=date(2026, 12, 12), date_to=date(2026, 12, 15)
    )
    assert clipped == (date(2026, 12, 12), date(2026, 12, 15), 3)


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


def test_party_period_invoice_block_shows_selected_range_not_checkout(db):
    company = Customer(
        phone=f"091{uuid.uuid4().hex[:7]}",
        name="مصرف الفترة",
        company_name="مصرف الفترة",
        customer_type=CustomerType.COMPANY,
        wallet_balance=Decimal("0"),
        is_active=True,
    )
    db.add(company)
    db.flush()
    rt = HotelRoomType(
        name_ar=f"نوع-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("490.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"P{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        nightly_price=Decimal("490.000"),
        is_active=True,
    )
    db.add(room)
    db.flush()
    start = date.today() + timedelta(days=2)
    checkout = start + timedelta(days=4)
    period_to = start + timedelta(days=3)
    booking = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name=company.company_name,
        guest_phone=company.phone,
        guest_email=None,
        check_in=start,
        check_out=checkout,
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
            booking_id=int(booking.id),
            full_name="نزيل الفترة",
            is_primary=True,
        )
    )
    db.flush()

    inv = build_party_consolidated_invoice(
        db,
        company,
        date_from=start,
        date_to=period_to,
        booking_ids=[int(booking.id)],
        filter_mode="date",
        charges_scope="accommodation",
    )
    assert inv.booking_count == 1
    block = inv.blocks[0]
    assert block.check_in == start
    assert block.check_out == period_to
    assert block.check_out != checkout
    assert block.accommodation == Decimal("1470.000")
    assert "3 ليلة" in block.lines[0].description
    assert inv.date_from == start
    assert inv.date_to == period_to

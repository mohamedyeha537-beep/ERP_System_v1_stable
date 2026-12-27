"""ذمم المغادرة يجب أن تطابق الفوليو — لا ذمة وهمية بعد تصفير الحساب."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_debt_folio_reconcile_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_debts import (  # noqa: E402
    cleanup_stale_debt_alerts,
    create_checkout_debt,
    debt_remaining,
    open_debts_summary,
    sync_open_debts_with_folio,
)
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelBookingDebtStatus,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hotel.nav_badges import invalidate_hotel_nav_badges  # noqa: E402
from modules.hotel.service import HotelError, open_room_charge  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleStatus  # noqa: E402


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


def _checked_out_booking(db, *, due_hint: Decimal = Decimal("30.000")) -> HotelBooking:
    rt = HotelRoomType(name_ar="ستوديو", base_price=due_hint, is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"REC-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل ذمة وهمية",
        room_id=room.id,
        check_in=today - timedelta(days=1),
        check_out=today,
        booking_status=BookingStatus.CHECKED_OUT,
        payment_status=BookingPaymentStatus.FULLY_PAID,
        accommodation_total=Decimal("0"),
        nightly_rate=Decimal("0"),
        paid_amount=Decimal("0"),
        discount_amount=Decimal("0"),
        adults=1,
    )
    db.add(booking)
    db.flush()
    return booking


def test_sync_closes_open_debt_when_folio_zero(db, monkeypatch):
    booking = _checked_out_booking(db)
    debt = create_checkout_debt(
        db, booking, Decimal("30.000"), note="سيدفع لاحقا"
    )
    assert debt.status == HotelBookingDebtStatus.OPEN
    assert debt_remaining(debt) == Decimal("30.000")

    folio = MagicMock()
    folio.balance = Decimal("0")
    monkeypatch.setattr(
        "modules.hotel.folio.build_folio", lambda *_a, **_k: folio
    )
    monkeypatch.setattr(
        "modules.hotel.folio.clear_folio_cache", lambda *_a, **_k: None
    )

    changed = sync_open_debts_with_folio(db, int(booking.id))
    assert changed >= 1
    db.refresh(debt)
    assert debt.status == HotelBookingDebtStatus.COLLECTED
    assert debt_remaining(debt) == Decimal("0")


def test_cleanup_stale_removes_phantom_from_summary(db, monkeypatch):
    booking = _checked_out_booking(db)
    create_checkout_debt(db, booking, Decimal("30.000"), note="سيدفع لاحقا")
    folio = MagicMock()
    folio.balance = Decimal("0")
    monkeypatch.setattr(
        "modules.hotel.folio.build_folio", lambda *_a, **_k: folio
    )
    monkeypatch.setattr(
        "modules.hotel.folio.clear_folio_cache", lambda *_a, **_k: None
    )

    before, total_before = open_debts_summary(db)
    assert any(int(d.booking_id) == int(booking.id) for d in before)
    assert total_before >= Decimal("30.000")

    changed = cleanup_stale_debt_alerts(db)
    assert changed >= 1
    after, total_after = open_debts_summary(db)
    assert all(int(d.booking_id) != int(booking.id) for d in after)


def test_open_room_charge_rejects_checked_out_booking(db):
    booking = _checked_out_booking(db)
    sale = Sale(
        status=SaleStatus.COMPLETED,
        total=Decimal("15.000"),
        context_type=SaleContext.ROOM,
        booking_id=int(booking.id),
    )
    db.add(sale)
    db.flush()
    with pytest.raises(HotelError) as exc:
        open_room_charge(
            db,
            sale_id=int(sale.id),
            room_id=int(booking.room_id),
            guest_name=booking.guest_name,
            note="وجبة بعد مغادرة",
            user_id=None,
            booking_id=int(booking.id),
        )
    assert "مغادر" in str(exc.value) or "مسكون" in str(exc.value)


def test_sync_bind_does_not_attach_post_checkout_charge_to_closed_stay(db):
    """مزامنة لا تعيد لصق وجبة بعد المغادرة على حجز مغادر."""
    from datetime import datetime, timezone

    from modules.hotel.models import RoomCharge
    from modules.sync.service import _bind_room_charge_to_stay

    booking = _checked_out_booking(db)
    booking.check_in = date.today() - timedelta(days=2)
    booking.check_out = date.today() - timedelta(days=1)
    db.flush()

    sale = Sale(
        status=SaleStatus.COMPLETED,
        total=Decimal("20.000"),
        context_type=SaleContext.ROOM,
        created_at=datetime.now(timezone.utc),
    )
    db.add(sale)
    db.flush()
    rc = RoomCharge(
        sale_id=int(sale.id),
        room_id=int(booking.room_id),
        booking_id=int(booking.id),
        guest_name_snapshot=booking.guest_name,
        is_settled=False,
        created_at=datetime.now(timezone.utc),
    )
    db.add(rc)
    db.flush()

    _bind_room_charge_to_stay(db, rc)
    assert rc.booking_id is None

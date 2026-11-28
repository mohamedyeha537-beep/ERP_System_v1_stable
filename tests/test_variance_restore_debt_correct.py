"""إعادة عجز العدّ الخاطئ إلى الخزينة + إعفاء مديونية وهمية."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_variance_restore_debt_correct_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingStatus,
    GuestType,
    HotelBookingDebtStatus,
    RecordKind,
)
from modules.hotel.booking_debts import (  # noqa: E402
    correct_false_booking_debt,
    create_checkout_debt,
    debt_remaining,
)
from modules.hotel.booking_service import create_booking, record_payment  # noqa: E402
from modules.hotel.folio import booking_balance_due  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    method_current_balance,
)
from modules.payments.shift_variance_models import (  # noqa: E402
    ShiftVarianceKind,
    ShiftVarianceSource,
    ShiftVarianceStatus,
)
from modules.payments.shift_variances import (  # noqa: E402
    create_shift_variance,
    restore_shortage_to_treasury,
)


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


def _admin_id(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def test_restore_shortage_to_reception(db):
    uid = _admin_id(db)
    row = create_shift_variance(
        db,
        source_type=ShiftVarianceSource.HOTEL_CLOSE,
        kind=ShiftVarianceKind.CASH,
        claimed_amount=Decimal("150.000"),
        received_amount=Decimal("0"),
        note="عدّ صفر بالخطأ",
        force_new=True,
    )
    assert row is not None
    assert row.difference < 0
    before = method_current_balance(
        db, int(ensure_hotel_reception_payment_methods(db)["CASH"].id)
    )
    out = restore_shortage_to_treasury(
        db,
        variance_id=int(row.id),
        destination="reception",
        resolved_by_id=uid,
        note="المبلغ كان موجوداً ولم يُعدّ",
    )
    db.flush()
    assert out.status == ShiftVarianceStatus.ADMIN_SETTLED
    after = method_current_balance(
        db, int(ensure_hotel_reception_payment_methods(db)["CASH"].id)
    )
    assert after - before == Decimal("150.000")


def test_correct_false_debt_zeros_balance_without_writeoff_loss(db):
    uid = _admin_id(db)
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("200.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="وهمي",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today - timedelta(days=1),
        check_out=today,
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    # لا دفع — متبقٍ كامل
    booking.booking_status = BookingStatus.CHECKED_OUT
    booking.record_kind = RecordKind.BOOKING
    db.flush()
    due = booking_balance_due(db, int(booking.id))
    assert due > 0
    debt = create_checkout_debt(
        db, booking, due, user_id=uid, note="متبقٍ وهمي"
    )
    assert debt.status == HotelBookingDebtStatus.OPEN
    out = correct_false_booking_debt(
        db,
        int(debt.id),
        reason="النزيل غادر ولا عليه شيء — نُسي الإقفال",
        user_id=uid,
    )
    db.flush()
    assert out.status == HotelBookingDebtStatus.CORRECTED
    assert debt_remaining(out) == Decimal("0")
    assert booking_balance_due(db, int(booking.id)) <= Decimal("0.0005")

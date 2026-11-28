"""عكس قيد مالي — صلاحية + أثر تشغيلي لاسترداد حجز."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_gl_reverse_entry_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import Permission, Role, User  # noqa: E402
from modules.authz.permissions import GL_REVERSE_ENTRY  # noqa: E402
from modules.authz.service import user_has_permission  # noqa: E402
from modules.gl.models import GlJournalEntry, GlJournalEntryStatus  # noqa: E402
from modules.gl.operational_reversal import (  # noqa: E402
    reverse_financial_by_source,
)
from modules.hotel.booking_models import GuestType, HotelBookingPaymentRefund  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    create_booking,
    record_payment,
    refund_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    ensure_hotel_treasury_payment_methods,
    record_owner_capital,
)
from sqlalchemy import select  # noqa: E402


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


def _admin(db) -> User:
    return db.query(User).filter(User.username == "admin").one()


def test_admin_has_reverse_permission(db):
    admin = _admin(db)
    assert user_has_permission(admin, GL_REVERSE_ENTRY)
    perm = db.scalar(select(Permission).where(Permission.code == GL_REVERSE_ENTRY))
    assert perm is not None


def test_treasury_role_does_not_include_reverse_by_default(db):
    from modules.authz.permissions import TREASURY_CLERK_ROLE_NAME_AR

    role = db.query(Role).filter(Role.name_ar == TREASURY_CLERK_ROLE_NAME_AR).one_or_none()
    assert role is not None
    codes = {p.code for p in role.permissions}
    assert GL_REVERSE_ENTRY not in codes


def test_reverse_hotel_refund_via_source(db):
    treas = ensure_hotel_treasury_payment_methods(db)
    record_owner_capital(
        db,
        to_payment_method_id=int(treas["CASH"].id),
        amount=Decimal("20000"),
        user_id=int(_admin(db).id),
        note="test",
    )
    recv = ensure_hotel_reception_payment_methods(db)
    cash = recv["CASH"]
    uid = int(_admin(db).id)

    rt = HotelRoomType(name_ar=f"T-{uuid.uuid4().hex[:5]}", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(number=f"R{uuid.uuid4().hex[:4]}", room_type_id=int(rt.id), is_active=True)
    db.add(room)
    db.flush()

    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل عكس",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=1),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    pay = record_payment(
        db,
        int(booking.id),
        amount=Decimal("500.000"),
        payment_method_id=int(cash.id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    ref = refund_payment(
        db,
        int(pay.id),
        amount=Decimal("100.000"),
        reason="خطأ",
        user_id=uid,
        payment_method_id=int(cash.id),
    )
    db.flush()
    paid_after_refund = Decimal(str(booking.paid_amount))
    assert paid_after_refund == Decimal("400.000")

    result = reverse_financial_by_source(
        db,
        source_type="hotel_booking_payment_refund",
        source_id=int(ref.id),
        user_id=uid,
        reason="تصحيح",
    )
    db.flush()
    assert result.gl_only is False
    assert result.category_ar == "استرداد"
    assert db.get(HotelBookingPaymentRefund, ref.id) is None
    assert Decimal(str(booking.paid_amount)) == Decimal("500.000")

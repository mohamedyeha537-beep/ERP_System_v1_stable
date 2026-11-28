"""تغيير سعر الليلة عند الحجز بموافقة أدمن (OTP) — يسري على الحجز فقط."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_price_override_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType  # noqa: E402
from modules.hotel.booking_service import create_booking  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.platform.business_domain import BusinessDomain  # noqa: E402
from modules.security.supervisor_otp import (  # noqa: E402
    PURPOSE_HOTEL_PRICE_OVERRIDE,
    _hash_code,
    clear_price_override_pending,
    peek_price_override_pending,
    stash_price_override_pending,
    verify_refund_otp,
    SupervisorOtpChallenge,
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


def test_price_override_applies_to_booking_only(db) -> None:
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("500.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"P{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        nightly_price=Decimal("500.000"),
        is_active=True,
    )
    db.add(room)
    db.flush()
    uid = int(db.query(User).filter(User.username == "admin").one().id)
    today = date.today()
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="سعر مخفّض",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        nightly_rate=Decimal("350.000"),
        user_id=uid,
        notify_created=False,
    )
    db.flush()
    db.refresh(room)
    assert Decimal(str(booking.nightly_rate)) == Decimal("350.000")
    assert Decimal(str(room.nightly_price)) == Decimal("500.000")


def test_verify_price_override_otp(db) -> None:
    from datetime import datetime, timedelta, timezone

    code = "123456"
    now = datetime.now(timezone.utc)
    ch = SupervisorOtpChallenge(
        purpose=PURPOSE_HOTEL_PRICE_OVERRIDE,
        domain=BusinessDomain.HOTEL.value,
        ref_type="room_price",
        ref_id=99,
        code_hash=_hash_code(code),
        expires_at=now + timedelta(minutes=5),
        attempts=0,
    )
    db.add(ch)
    db.commit()
    got = verify_refund_otp(
        db,
        purpose=PURPOSE_HOTEL_PRICE_OVERRIDE,
        domain=BusinessDomain.HOTEL,
        ref_type="room_price",
        ref_id=99,
        code=code,
    )
    assert got.id == ch.id
    assert got.consumed_at is not None


def test_stash_price_override_pending_roundtrip() -> None:
    session: dict = {}
    stash_price_override_pending(
        session,
        room_id=7,
        new_rate="300.000",
        catalog_rate="400.000",
        check_in="2026-09-07",
        check_out="2026-09-09",
    )
    pending = peek_price_override_pending(session)
    assert pending is not None
    assert int(pending["room_id"]) == 7
    assert pending["new_rate"] == "300.000"
    clear_price_override_pending(session)
    assert peek_price_override_pending(session) is None

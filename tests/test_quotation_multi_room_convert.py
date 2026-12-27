"""تحويل عرض متعدد الشقق ينشئ حجزاً لكل شقة."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_q_multi_room_{uuid.uuid4().hex[:8]}.db"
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
    QuotationStatus,
    RecordKind,
)
from modules.hotel.booking_service import (  # noqa: E402
    convert_quotation_to_booking,
    create_booking,
    expand_converted_quotation_rooms,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.quotation_rooms import (  # noqa: E402
    normalize_offer_lines_for_allocation,
    parse_quotation_offer_lines,
)
from modules.settings.service import invalidate_settings_cache, set_setting  # noqa: E402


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


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _rooms(db, n: int = 5):
    rt = HotelRoomType(
        name_ar=f"TM-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("500.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    rooms = []
    for i in range(n):
        r = HotelRoom(
            number=f"{300 + i}",
            name_ar=f"غرفة {300 + i}",
            room_type_id=int(rt.id),
            nightly_price=Decimal("500.000"),
            is_active=True,
        )
        db.add(r)
        rooms.append(r)
    db.flush()
    return rt, rooms


def test_normalize_distinct_rooms_with_inflated_qty():
    lines = [
        {"label": f"غرفة {300+i} (#{300+i})", "qty": 3, "rate": Decimal("500"), "room_number": str(300 + i)}
        for i in range(5)
    ]
    out = normalize_offer_lines_for_allocation(lines)
    assert len(out) == 5
    assert all(int(ln["qty"]) == 1 for ln in out)


def test_convert_multi_room_quotation_creates_siblings(db):
    set_setting(db, "hotel_booking_prepayment_percent", "0")
    invalidate_settings_cache()
    _rt, rooms = _rooms(db, 5)
    today = date.today() + timedelta(days=3)
    co = today + timedelta(days=1)
    parts = []
    for r in rooms:
        parts.append(
            f"{r.name_ar} (#{r.number}) × 3 — 500.000 د.ل/ليلة × 1 ليلة = 1500.000 د.ل"
        )
    q = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="شركة متعددة",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=co,
        room_type_id=int(rooms[0].room_type_id),
        room_id=int(rooms[0].id),
        adults=1,
        children=0,
        user_id=_uid(db),
        notify_created=False,
        record_kind=RecordKind.QUOTATION,
        company_name="شركة متعددة",
        nightly_rate=Decimal("2500.000"),
    )
    q.quotation_status = QuotationStatus.ACCEPTED
    q.quotation_notes = "شقق العرض:\n" + "\n".join(parts)
    q.accommodation_total = Decimal("7500.000")
    db.flush()

    assert len(parse_quotation_offer_lines(q)) == 5

    primary, siblings = convert_quotation_to_booking(
        db,
        int(q.id),
        user_id=_uid(db),
        auto_confirm=True,
        require_payment=True,
        payment_amount=Decimal("0"),
        payment_method_id=None,
    )
    assert primary.booking_status == BookingStatus.CONFIRMED
    assert len(siblings) == 4
    room_ids = {int(primary.room_id)} | {int(s.room_id) for s in siblings}
    assert room_ids == {int(r.id) for r in rooms}


def test_expand_converted_creates_missing_rooms(db):
    set_setting(db, "hotel_booking_prepayment_percent", "0")
    invalidate_settings_cache()
    _rt, rooms = _rooms(db, 5)
    today = date.today() + timedelta(days=4)
    co = today + timedelta(days=1)
    parts = [
        f"{r.name_ar} (#{r.number}) × 1 — 500.000 د.ل/ليلة × 1 ليلة = 500.000 د.ل"
        for r in rooms
    ]
    q = create_booking(
        db,
        guest_type=GuestType.COMPANY,
        guest_name="توسع",
        guest_phone=f"092{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=co,
        room_type_id=int(rooms[0].room_type_id),
        room_id=int(rooms[0].id),
        adults=1,
        children=0,
        user_id=_uid(db),
        notify_created=False,
        record_kind=RecordKind.QUOTATION,
        company_name="توسع",
        nightly_rate=Decimal("500.000"),
    )
    q.quotation_status = QuotationStatus.ACCEPTED
    q.quotation_notes = "شقق العرض:\n" + "\n".join(parts)
    db.flush()

    # محاكاة التحويل القديم (شقة واحدة فقط)
    q.record_kind = RecordKind.BOOKING
    q.quotation_status = QuotationStatus.CONVERTED
    q.booking_status = BookingStatus.CONFIRMED
    db.flush()

    created = expand_converted_quotation_rooms(db, int(q.id), user_id=_uid(db))
    assert len(created) == 4

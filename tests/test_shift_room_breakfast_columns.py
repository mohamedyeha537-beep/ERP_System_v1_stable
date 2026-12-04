"""أعمدة الإفطار وحساب الشقق في قائمة جلسات الكاشير."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_shift_bf_cols_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.models import HotelRoom, RoomCharge  # noqa: E402
from modules.hotel.booking_models import HotelRoomType  # noqa: E402
from modules.pos_shifts.models import PosShift, PosShiftStatus  # noqa: E402
from modules.pos_shifts.shift_reports import (  # noqa: E402
    _room_breakfast_totals_by_shift,
    list_shifts_index,
)
from modules.sales.models import Sale, SaleContext, SaleSource, SaleStatus  # noqa: E402
from modules.sales.service import sale_context_label_ar, sale_room_numbers  # noqa: E402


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


def test_room_breakfast_split_by_shift(db) -> None:
    rt = HotelRoomType(name_ar="ستوديو", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number="R1",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة",
    )
    db.add(room)
    db.flush()

    sh = PosShift(
        status=PosShiftStatus.OPEN,
        opened_at=datetime.now(timezone.utc),
        user_id=1,
    )
    db.add(sh)
    db.flush()

    bf = Sale(
        status=SaleStatus.COMPLETED,
        total=Decimal("40.000"),
        source=SaleSource.POS,
        pos_shift_id=sh.id,
        context_type=SaleContext.ROOM,
    )
    guest = Sale(
        status=SaleStatus.COMPLETED,
        total=Decimal("115.000"),
        source=SaleSource.POS,
        pos_shift_id=sh.id,
        context_type=SaleContext.ROOM,
    )
    db.add_all([bf, guest])
    db.flush()
    db.add(
        RoomCharge(
            sale_id=bf.id,
            room_id=room.id,
            is_settled=False,
            created_at=datetime.now(timezone.utc),
        )
    )
    db.add(
        RoomCharge(
            sale_id=guest.id,
            room_id=room.id,
            is_settled=False,
            created_at=datetime.now(timezone.utc),
        )
    )
    db.commit()

    def _is_bf(_db, sale):
        return int(sale.id) == int(bf.id)

    with patch(
        "modules.hotel.breakfast_settle.sale_is_hotel_breakfast",
        side_effect=_is_bf,
    ):
        totals = _room_breakfast_totals_by_shift(db, [sh.id])
        breakfast, room_meals = totals[sh.id]
        assert breakfast == Decimal("40.000")
        assert room_meals == Decimal("115.000")

        rows, _ = list_shifts_index(db, status_filter="open", limit=20, offset=0)
        row = next(r for r in rows if r.shift_id == sh.id)
        assert row.breakfast_sales == Decimal("40.000")
        assert row.room_account_sales == Decimal("115.000")
        assert row.sales_total == Decimal("155.000")
        assert sale_room_numbers(db, [guest.id])[guest.id] == "R1"
        assert sale_context_label_ar(guest, room_number="R1") == "شقة R1"

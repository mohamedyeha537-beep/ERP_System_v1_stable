"""فلترة فترة وجبات الشقق/الإفطار + وضوح عدد الفواتير مقابل الشقق."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, insert
from sqlalchemy.orm import Session

from app.datetime_local import local_day_start_utc, now_local
from infra.db import Base
from infra.model_registry import import_all_models
from modules.hotel import settle_index
from modules.hotel.models import HotelRoom, RoomCharge
from modules.hotel.booking_models import HotelProperty
from modules.payments.models import PaymentMethod
from modules.sales.models import Sale, SaleContext, SaleStatus
from modules.settings.service import invalidate_settings_cache


@pytest.fixture
def db():
    import_all_models()
    invalidate_settings_cache()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [HotelProperty(id=1, name_ar="Hotel"), PaymentMethod(id=1, name_ar="Cash")]
        )
        session.flush()
        session.add(HotelRoom(id=1, number="101", property_id=1))
        session.add(HotelRoom(id=2, number="202", property_id=1))
        session.flush()
        yield session
    engine.dispose()
    invalidate_settings_cache()


def _add_open_charge(db: Session, *, sale_id: int, room_id: int, total: int, created_at: datetime):
    db.execute(
        insert(Sale).values(
            id=sale_id,
            context_type=SaleContext.ROOM,
            status=SaleStatus.COMPLETED,
            total=total,
            created_at=created_at,
        )
    )
    db.execute(
        insert(RoomCharge).values(
            id=sale_id,
            room_id=room_id,
            sale_id=sale_id,
            guest_name_snapshot="Guest",
            is_settled=False,
            created_at=created_at,
        )
    )


def test_resolve_settle_period_presets():
    start, end, key = settle_index.resolve_settle_period("day", "", "")
    assert key == "day"
    assert end > start
    start2, end2, key2 = settle_index.resolve_settle_period("all", "", "")
    assert key2 == "all"
    assert start2 is None and end2 is None


def test_week_period_is_rolling_seven_days_not_monday_start():
    """قبل الإصلاح: أسبوع الاثنين كان يخفي فواتير السبت/الأحد يوم الاثنين."""
    start, end, key = settle_index.resolve_settle_period("week", "", "")
    assert key == "week"
    assert start is not None and end is not None
    span = end - start
    assert timedelta(days=6, hours=23) <= span <= timedelta(days=7, hours=1)


def test_resolve_settle_period_custom_range():
    start, end, key = settle_index.resolve_settle_period(
        "range", "2026-12-01", "2026-12-07"
    )
    assert key == "range"
    assert start is not None and end is not None
    assert end > start


def test_load_settle_index_filters_by_sale_created_at(db: Session):
    today = now_local().date()
    today_utc = local_day_start_utc(today)
    old = today_utc - timedelta(days=10)
    yesterday = today_utc - timedelta(hours=12)
    _add_open_charge(db, sale_id=1, room_id=1, total=50, created_at=today_utc + timedelta(hours=2))
    _add_open_charge(db, sale_id=2, room_id=2, total=30, created_at=old)
    _add_open_charge(db, sale_id=3, room_id=1, total=20, created_at=yesterday)
    db.commit()

    day_start, day_end, _ = settle_index.resolve_settle_period("day", "", "")
    by_room, _, _, _ = settle_index.load_settle_index(
        db, created_from=day_start, created_to=day_end
    )
    assert set(by_room.keys()) == {1}
    assert len(by_room[1]) == 1
    assert by_room[1][0].outstanding == Decimal("50.000")

    week_start, week_end, _ = settle_index.resolve_settle_period("week", "", "")
    week_rooms, _, _, _ = settle_index.load_settle_index(
        db, created_from=week_start, created_to=week_end
    )
    assert set(week_rooms.keys()) == {1}
    assert {c.sale_id for c in week_rooms[1]} == {1, 3}

    all_rooms, _, _, _ = settle_index.load_settle_index(db)
    assert set(all_rooms.keys()) == {1, 2}


def test_invoice_vs_room_counts_helper():
    """11 فاتورة في 4 شقق — المعروض بطاقات شقق وليس فواتير."""
    by_room = {
        1: [object(), object(), object()],
        2: [object()],
        3: [object(), object()],
        4: [object()],
    }
    inv, rooms = settle_index.invoice_and_room_counts(by_room)
    assert inv == 7
    assert rooms == 4

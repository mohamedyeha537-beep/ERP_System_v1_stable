"""اختبارات حد ليلة سابقة قبل الظهر (مثال 07:59 نعم / 08:01 لا)."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_prev_night_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.datetime_local import store_timezone  # noqa: E402
from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.checkin_stay import (  # noqa: E402
    booking_billing_start,
    booking_stay_units,
    charges_previous_operating_night,
    checkin_stay_policy,
    save_checkin_stay_settings,
    stay_units_from_hours,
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
            save_checkin_stay_settings(
                session,
                enabled=True,
                check_in_time="14:00",
                full_night_hours=4,
                half_night_hours=0,
                business_day_cutoff="12:00",
            )
            session.commit()
            yield session
            session.rollback()
    _fresh_db()


def _at(day: date, hhmm: str) -> datetime:
    h, m = [int(x) for x in hhmm.split(":")]
    return datetime(day.year, day.month, day.day, h, m, tzinfo=store_timezone())


def test_759_charges_previous_night_801_does_not(db) -> None:
    pol = checkin_stay_policy(db)
    assert pol.previous_night_hours == 4
    assert pol.business_day_cutoff == "12:00"
    day = date(2026, 9, 3)
    assert charges_previous_operating_night(_at(day, "07:59"), pol) is True
    assert charges_previous_operating_night(_at(day, "08:00"), pol) is False
    assert charges_previous_operating_night(_at(day, "08:01"), pol) is False
    assert charges_previous_operating_night(_at(day, "11:59"), pol) is False
    assert charges_previous_operating_night(_at(day, "12:00"), pol) is False


def test_billing_start_759_vs_801(db) -> None:
    day = date(2026, 9, 3)
    assert booking_billing_start(db, check_in=day, check_in_time="07:59") == day - timedelta(
        days=1
    )
    assert booking_billing_start(db, check_in=day, check_in_time="08:01") == day


def test_stay_units_two_nights_vs_one(db) -> None:
    day = date(2026, 9, 3)
    nxt = day + timedelta(days=1)
    # 07:59 → ليلة سابقة + ليلة اليوم = ليلتان حتى مغادرة الغد ظهراً
    assert booking_stay_units(
        db, check_in=day, check_out=nxt, check_in_time="07:59", check_out_time="12:00"
    ) == Decimal("2")
    # 08:01 → بلا ليلة سابقة = ليلة واحدة
    assert booking_stay_units(
        db, check_in=day, check_out=nxt, check_in_time="08:01", check_out_time="12:00"
    ) == Decimal("1")


def test_prepayment_due_matches_one_night_after_8am(db) -> None:
    """التحقق من الدفع يجب أن يطابق واجهة «ليلة واحدة» بعد 08:00."""
    from modules.hotel.booking_service import booking_amount_due
    from modules.hotel.models import HotelRoomType

    rt = HotelRoomType(
        name_ar=f"غ-{uuid.uuid4().hex[:6]}",
        base_price=Decimal("590.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    day = date(2026, 9, 3)
    nxt = day + timedelta(days=1)
    due_801 = booking_amount_due(
        db,
        room_type_id=int(rt.id),
        check_in=day,
        check_out=nxt,
        nightly_rate=Decimal("590.000"),
        check_in_time="08:01",
        check_out_time="12:00",
    )
    due_759 = booking_amount_due(
        db,
        room_type_id=int(rt.id),
        check_in=day,
        check_out=nxt,
        nightly_rate=Decimal("590.000"),
        check_in_time="07:59",
        check_out_time="12:00",
    )
    assert due_801 == Decimal("590.000")
    assert due_759 == Decimal("1180.000")


def test_no_half_night_units() -> None:
    assert stay_units_from_hours(1, full_night_hours=4, half_night_hours=1) == Decimal("1")
    assert stay_units_from_hours(0, full_night_hours=4, half_night_hours=1) == Decimal("0")

"""نسبة إشغال الحجوزات = ليالي الفترة ÷ الإشغال العام (الشقق × الأيام)."""
from __future__ import annotations

import os
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_booking_occupancy_rate_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import reset_engine  # noqa: E402
from modules.hotel.occupancy_rate import (  # noqa: E402
    booking_occupancy_snapshot,
    occupancy_percent,
    period_day_count,
    unique_occupied_room_nights,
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
def client():
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    _fresh_db()


def _login(client: TestClient) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def test_occupancy_percent_six_of_nineteen_rooms():
    assert occupancy_percent(6, 19) == 31.6


def test_occupancy_percent_zero_capacity_is_zero():
    assert occupancy_percent(4, 0) == 0.0
    assert occupancy_percent(0, 19) == 0.0


def test_period_day_count_is_inclusive():
    assert period_day_count(date(2026, 12, 20), date(2026, 12, 20)) == 1
    assert period_day_count(date(2026, 12, 1), date(2026, 12, 31)) == 31
    assert period_day_count(date(2026, 12, 20), date(2026, 12, 1)) == 20


def test_unique_room_nights_does_not_double_count_overlap():
    claims = [
        (1, 10, date(2026, 12, 20)),
        (2, 10, date(2026, 12, 20)),
        (3, 11, date(2026, 12, 20)),
    ]
    assert unique_occupied_room_nights(claims) == 2


def test_unique_room_nights_ignores_rooms_outside_inventory():
    claims = [
        (1, 10, date(2026, 12, 20)),
        (2, 99, date(2026, 12, 20)),
    ]
    assert unique_occupied_room_nights(claims, inventory_room_ids={10, 11}) == 1


def test_booking_occupancy_is_share_of_general_capacity():
    snap = booking_occupancy_snapshot(
        occupied_room_nights=6,
        inventory=19,
        date_from=date(2026, 12, 20),
        date_to=date(2026, 12, 20),
        live_occupied=0,
    )
    assert snap["period_days"] == 1
    assert snap["capacity_room_nights"] == 19
    assert snap["booking_occupancy_rate"] == 31.6
    assert snap["general_occupancy_rate"] == 0.0


def test_month_occupancy_uses_room_nights_not_unique_rooms():
    snap = booking_occupancy_snapshot(
        occupied_room_nights=6,
        inventory=19,
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 30),
        live_occupied=6,
    )
    assert snap["period_days"] == 30
    assert snap["capacity_room_nights"] == 570
    assert snap["booking_occupancy_rate"] == 1.1
    assert snap["general_occupancy_rate"] == 31.6


def test_rental_report_shows_booking_occupancy_percent(client: TestClient) -> None:
    _login(client)
    r = client.get(
        "/admin/hotel/reports/bookings?from=2026-12-20&to=2026-12-20",
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert "نسبة إشغال الحجوزات" in r.text
    assert "نسبة الإشغال العام" in r.text
    assert "٪" in r.text
    assert "live_occupied" not in r.text

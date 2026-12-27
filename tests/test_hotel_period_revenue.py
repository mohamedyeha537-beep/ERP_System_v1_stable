"""تقرير تأجير الشقق يحتسب ليالي الفترة فقط، لا قيمة الإقامة كاملة."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_hotel_period_revenue_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import GuestType, RecordKind  # noqa: E402
from modules.hotel.booking_service import add_booking_service, create_booking  # noqa: E402
from modules.hotel.bookings_report import hotel_bookings_in_period  # noqa: E402
from modules.hotel.folio import build_folio, clear_folio_cache  # noqa: E402
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.stay_rate_slices import dump_stay_rate_slices  # noqa: E402

NOV_START = datetime(2026, 11, 1)
NOV_END = datetime(2026, 12, 1)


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


def _room(db, price: Decimal = Decimal("500.000")):
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=price,
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
        nightly_price=price,
    )
    db.add(room)
    db.flush()
    return rt, room


def _booking(
    db,
    *,
    check_in: date,
    check_out: date,
    rate: Decimal = Decimal("500.000"),
    discount: Decimal = Decimal("0"),
    record_kind: RecordKind = RecordKind.BOOKING,
    name: str = "نزيل",
):
    rt, room = _room(db, rate)
    booking = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name=name,
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=check_in,
        check_out=check_out,
        check_in_time="14:00" if check_in != check_out else "10:00",
        check_out_time="12:00" if check_in != check_out else "18:00",
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        nightly_rate=rate,
        discount_amount=discount,
        record_kind=record_kind,
        user_id=_uid(db),
        notify_created=False,
    )
    db.flush()
    return booking


def _november(db):
    clear_folio_cache(db)
    return hotel_bookings_in_period(db, NOV_START, NOV_END)


def test_crossing_stay_counts_only_november_nights_and_value(db):
    """إقامة 20 أكتوبر → 10 نوفمبر لا تُحمَّل كاملة على تقرير نوفمبر."""
    booking = _booking(
        db,
        check_in=date(2026, 10, 20),
        check_out=date(2026, 11, 10),
        rate=Decimal("500.000"),
    )
    folio = build_folio(db, booking.id)
    assert booking.nights == 21
    assert folio.accommodation == Decimal("10500.000")

    rows, summary = _november(db)
    assert summary.booking_count == 1
    assert summary.nights_total == 9
    assert summary.accommodation_total == Decimal("4500.000")
    assert summary.folio_total == Decimal("4500.000")
    assert rows[0].nights == 9
    assert rows[0].accommodation_total == Decimal("4500.000")
    assert rows[0].folio_total == Decimal("4500.000")
    # تسوية الحجز تبقى قيمة الإقامة كاملة، لا تُخلط مع مبيعات الفترة
    assert rows[0].stay_folio_total == folio.total
    assert rows[0].paid_amount == folio.paid
    assert rows[0].balance == (folio.balance if folio.balance > 0 else Decimal("0"))


def test_stay_fully_inside_period_keeps_folio_total(db):
    booking = _booking(
        db,
        check_in=date(2026, 11, 3),
        check_out=date(2026, 11, 6),
        rate=Decimal("590.000"),
    )
    folio = build_folio(db, booking.id)
    _rows, summary = _november(db)
    assert summary.nights_total == 3
    assert summary.accommodation_total == folio.accommodation
    assert summary.folio_total == folio.total


def test_october_only_stay_is_absent_from_november(db):
    _booking(
        db,
        check_in=date(2026, 10, 1),
        check_out=date(2026, 10, 20),
        rate=Decimal("500.000"),
    )
    rows, summary = _november(db)
    assert rows == []
    assert summary.folio_total == Decimal("0")
    assert summary.nights_total == 0


def test_discount_is_spread_across_stay_nights(db):
    booking = _booking(
        db,
        check_in=date(2026, 10, 22),
        check_out=date(2026, 11, 1),
        rate=Decimal("500.000"),
        discount=Decimal("100.000"),
    )
    folio = build_folio(db, booking.id)
    assert booking.nights == 10
    assert folio.accommodation == Decimal("4900.000")
    _rows, summary = _november(db)
    # ليلة 31 أكتوبر خارج نوفمبر؛ لا ليالي نوفمبر لأن المغادرة 1 نوفمبر
    assert summary.nights_total == 0
    assert summary.accommodation_total == Decimal("0.000")

    booking.check_out = date(2026, 11, 2)
    booking.accommodation_total = Decimal("5500.000")
    db.flush()
    clear_folio_cache(db)
    _rows, summary = _november(db)
    # 11 ليلة، خصم 100 → صافي 5400، وليلة 1 نوفمبر هي آخر ليلة فتحمّل فرق التقريب
    assert summary.nights_total == 1
    unit = (Decimal("5400.000") / Decimal(11)).quantize(Decimal("0.001"))
    remainder = (Decimal("5400.000") - unit * 10).quantize(Decimal("0.001"))
    assert summary.accommodation_total == remainder


def test_rate_slices_charge_the_nights_inside_the_period(db):
    booking = _booking(
        db,
        check_in=date(2026, 10, 22),
        check_out=date(2026, 11, 11),
        rate=Decimal("400.000"),
    )
    booking.stay_rate_slices = dump_stay_rate_slices(
        [(10, Decimal("400.000")), (10, Decimal("700.000"))]
    )
    booking.accommodation_total = Decimal("11000.000")
    db.flush()
    clear_folio_cache(db)
    folio = build_folio(db, booking.id)
    assert folio.accommodation == Decimal("11000.000")
    _rows, summary = _november(db)
    # 22–31 أكتوبر = 10 ليالٍ بسعر 400، 1–10 نوفمبر = 10 ليالٍ بسعر 700
    assert summary.nights_total == 10
    assert summary.accommodation_total == Decimal("7000.000")


def test_crossing_stay_service_outside_period_is_not_november_sales(db):
    booking = _booking(
        db,
        check_in=date(2026, 10, 20),
        check_out=date(2026, 11, 10),
        rate=Decimal("500.000"),
    )
    svc = add_booking_service(
        db,
        int(booking.id),
        name_ar="غسيل",
        quantity=Decimal("1"),
        unit_price=Decimal("80.000"),
        user_id=_uid(db),
        notify=False,
    )
    svc.created_at = datetime(2026, 10, 25, 10, 0, tzinfo=timezone.utc)
    db.flush()
    clear_folio_cache(db)
    folio = build_folio(db, booking.id)
    assert folio.total == Decimal("10580.000")

    _rows, summary = _november(db)
    assert summary.accommodation_total == Decimal("4500.000")
    assert summary.folio_total == Decimal("4500.000")

    svc.created_at = datetime(2026, 11, 4, 10, 0, tzinfo=timezone.utc)
    db.flush()
    clear_folio_cache(db)
    _rows, summary = _november(db)
    assert summary.folio_total == Decimal("4580.000")


def test_quotation_is_excluded_from_period_sales(db):
    _booking(
        db,
        check_in=date(2026, 11, 2),
        check_out=date(2026, 11, 5),
        rate=Decimal("500.000"),
        record_kind=RecordKind.QUOTATION,
        name="عرض",
    )
    rows, summary = _november(db)
    assert rows == []
    assert summary.folio_total == Decimal("0")


def test_same_day_stay_counts_one_night_in_its_period(db):
    booking = _booking(
        db,
        check_in=date(2026, 11, 8),
        check_out=date(2026, 11, 8),
        rate=Decimal("500.000"),
    )
    assert booking.nights == 1
    _rows, summary = _november(db)
    assert summary.nights_total == 1
    assert summary.accommodation_total == Decimal("500.000")

    day_rows, day_summary = hotel_bookings_in_period(
        db, datetime(2026, 11, 8), datetime(2026, 11, 9)
    )
    assert len(day_rows) == 1
    assert day_summary.nights_total == 1
    assert day_summary.accommodation_total == Decimal("500.000")


def test_same_day_stay_on_period_start_is_included(db):
    _booking(
        db,
        check_in=date(2026, 11, 1),
        check_out=date(2026, 11, 1),
        rate=Decimal("500.000"),
    )
    _rows, summary = _november(db)
    assert summary.nights_total == 1
    assert summary.folio_total == Decimal("500.000")


def test_checkout_morning_extra_belongs_to_checkout_day(db):
    booking = _booking(
        db,
        check_in=date(2026, 10, 28),
        check_out=date(2026, 11, 1),
        rate=Decimal("500.000"),
    )
    svc = add_booking_service(
        db,
        int(booking.id),
        name_ar="إفطار إضافي",
        quantity=Decimal("1"),
        unit_price=Decimal("40.000"),
        user_id=_uid(db),
        notify=False,
    )
    svc.created_at = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
    db.flush()
    clear_folio_cache(db)

    oct_rows, oct_summary = hotel_bookings_in_period(
        db, datetime(2026, 10, 1), datetime(2026, 11, 1)
    )
    assert oct_summary.nights_total == 4
    assert oct_summary.accommodation_total == Decimal("2000.000")
    assert oct_summary.folio_total == Decimal("2000.000")
    assert oct_rows[0].folio_total == Decimal("2000.000")

    nov_rows, nov_summary = _november(db)
    assert nov_summary.nights_total == 0
    assert nov_summary.folio_total == Decimal("40.000")
    assert nov_rows[0].folio_total == Decimal("40.000")


def test_overlapping_room_nights_are_flagged_not_dropped(db):
    first = _booking(
        db,
        check_in=date(2026, 11, 1),
        check_out=date(2026, 11, 6),
        rate=Decimal("500.000"),
        name="أول",
    )
    second = _booking(
        db,
        check_in=date(2026, 11, 3),
        check_out=date(2026, 11, 5),
        rate=Decimal("500.000"),
        name="ثان",
    )
    # تداخل مسجّل على نفس الشقة — التقرير لا يخفي الحجز، ويُظهر التحذير
    second.room_id = first.room_id
    db.flush()
    _rows, summary = _november(db)
    assert summary.booking_count == 2
    assert summary.folio_total == Decimal("3500.000")
    assert summary.overlap_room_nights == 2
    assert summary.overlap_booking_count == 2


def test_finance_utc_bounds_follow_store_calendar(db):
    """حدود تقارير المالية بتوقيت UTC لا تُزيح يوم الفترة إلى اليوم السابق."""
    _booking(
        db,
        check_in=date(2026, 10, 30),
        check_out=date(2026, 11, 1),
        rate=Decimal("500.000"),
        name="أكتوبر",
    )
    _booking(
        db,
        check_in=date(2026, 11, 1),
        check_out=date(2026, 11, 2),
        rate=Decimal("500.000"),
        name="نوفمبر",
    )
    # 1 نوفمبر 00:00 طرابلس = 31 أكتوبر 22:00 UTC، والنهاية الحصرية 1 ديسمبر = 30 نوفمبر 22:00 UTC
    start = datetime(2026, 10, 31, 22, 0, tzinfo=timezone.utc)
    end = datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc)
    rows, summary = hotel_bookings_in_period(db, start, end)
    assert summary.booking_count == 1
    assert rows[0].guest_name == "نوفمبر"
    assert summary.nights_total == 1
    assert summary.accommodation_total == Decimal("500.000")

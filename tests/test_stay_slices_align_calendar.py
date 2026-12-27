"""ليالي التقويم والشرائح يجب أن تتطابق — لا عرض 4 ليال بمبلغ 3."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from modules.hotel.stay_rate_slices import (
    align_slices_to_calendar_nights,
    billed_nights,
    calendar_nights,
    dump_stay_rate_slices,
    parse_stay_rate_slices,
    rewrite_slices_to_priced_calendar,
)


def test_align_adds_missing_night_to_slices():
    today = date.today()
    booking = SimpleNamespace(
        check_in=today - timedelta(days=3),
        check_out=today + timedelta(days=1),  # 4 calendar nights
        first_chargeable_night=today - timedelta(days=3),
        accommodation_total=Decimal("1770.000"),
        nightly_rate=Decimal("590.000"),
        stay_rate_slices=dump_stay_rate_slices([(3, Decimal("590.000"))]),
    )
    # mimic HotelBooking.nights property
    start = booking.first_chargeable_night
    booking.nights = max(0, (booking.check_out - start).days)

    assert calendar_nights(booking) == 4
    assert billed_nights(booking) == 3

    added = align_slices_to_calendar_nights(booking, nightly_rate=Decimal("590.000"))
    assert added == 1
    assert billed_nights(booking) == 4
    assert booking.accommodation_total == Decimal("2360.000")
    assert parse_stay_rate_slices(booking.stay_rate_slices) == [
        (4, Decimal("590.000"))
    ]


def test_align_noop_when_already_matched():
    today = date.today()
    booking = SimpleNamespace(
        check_in=today,
        check_out=today + timedelta(days=3),
        first_chargeable_night=today,
        accommodation_total=Decimal("1770.000"),
        nightly_rate=Decimal("590.000"),
        stay_rate_slices=dump_stay_rate_slices([(3, Decimal("590.000"))]),
        nights=3,
    )
    assert align_slices_to_calendar_nights(booking, nightly_rate=Decimal("590")) == 0
    assert booking.accommodation_total == Decimal("1770.000")


def test_rewrite_slices_follows_priced_calendar_nights():
    today = date.today()
    booking = SimpleNamespace(
        check_in=today,
        check_out=today + timedelta(days=1),
        first_chargeable_night=today,
        accommodation_total=Decimal("390.000"),
        nightly_rate=Decimal("390.000"),
        stay_rate_slices=dump_stay_rate_slices([(3, Decimal("390.000"))]),
        nights=1,
    )
    rewrite_slices_to_priced_calendar(booking)
    assert billed_nights(booking) == 1
    assert parse_stay_rate_slices(booking.stay_rate_slices) == [
        (1, Decimal("390.000"))
    ]
    assert booking.accommodation_total == Decimal("390.000")

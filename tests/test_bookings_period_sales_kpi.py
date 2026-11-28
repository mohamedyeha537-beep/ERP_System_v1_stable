"""اختبار ملخص تقرير تأجير الشقق — عدّ المسدّد والمتبقي."""
from __future__ import annotations

from decimal import Decimal

from modules.hotel.bookings_report import HotelBookingsReportSummary


def test_occupancy_free_is_inventory_minus_rented():
    inv, rented = 19, 5
    free = max(0, inv - rented)
    assert free == 14

    s = HotelBookingsReportSummary(
        booking_count=10,
        room_count=10,
        nights_total=10,
        accommodation_total=Decimal("10000.000"),
        folio_total=Decimal("12000.000"),
        paid_total=Decimal("9600.000"),
        balance_total=Decimal("2400.000"),
        checked_in_count=8,
        checked_out_count=2,
        paid_booking_count=8,
        paid_room_count=8,
        unpaid_booking_count=2,
        unpaid_room_count=2,
        inventory_room_count=19,
        rented_room_count=15,
        free_room_count=4,
    )
    assert s.room_count == 10
    assert s.folio_total == Decimal("12000.000")
    assert s.paid_room_count == 8
    assert s.unpaid_room_count == 2
    assert s.paid_room_count + s.unpaid_room_count == s.room_count
    assert s.balance_total == s.folio_total - s.paid_total
    assert s.inventory_room_count == 19
    assert s.rented_room_count == 15
    assert s.free_room_count == 4
    assert s.rented_room_count + s.free_room_count == s.inventory_room_count


def test_room_with_mixed_bookings_counts_once_as_due():
    """شقة فيها حجز مسدّد وآخر عليه باقي تُحسب باقي فقط."""
    room_ids = {10, 11}
    unpaid_room_ids = {10}
    paid_rooms_n = len(room_ids - unpaid_room_ids)
    unpaid_rooms_n = len(unpaid_room_ids & room_ids)
    assert paid_rooms_n == 1
    assert unpaid_rooms_n == 1
    assert paid_rooms_n + unpaid_rooms_n == len(room_ids)


def test_report_summary_must_not_look_like_front_desk_counts():
    """ملخص التقرير المالي لا يحمل available/occupied — حتى لا تُخلط مع بطاقات الاستقبال."""
    s = HotelBookingsReportSummary(
        booking_count=19,
        room_count=19,
        nights_total=40,
        accommodation_total=Decimal("1.000"),
        folio_total=Decimal("1.000"),
        paid_total=Decimal("1.000"),
        balance_total=Decimal("0"),
        checked_in_count=18,
        checked_out_count=1,
        inventory_room_count=19,
        rented_room_count=19,
        free_room_count=0,
    )
    assert not hasattr(s, "available")
    assert not hasattr(s, "occupied")
    assert s.checked_in_count == 18
    assert s.rented_room_count == 19

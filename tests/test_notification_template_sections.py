"""تصنيف وفلترة أقسام قوالب الإشعارات."""
from __future__ import annotations

from modules.notifications.events import (
    event_matches_section,
    event_section,
    section_label,
)


def test_event_section_splits_restaurant_hotel_laundry():
    assert event_section("order.created") == "restaurant"
    assert event_section("kitchen.ticket_created") == "restaurant"
    assert event_section("pos.shift_closed") == "restaurant"
    assert event_section("customer.created") == "restaurant"
    assert event_section("hotel.booking_confirmed") == "hotel"
    assert event_section("hotel.laundry_order") == "laundry"
    assert event_section("hotel.laundry_status") == "laundry"
    assert event_section("inventory.low_stock") == "inventory"
    assert event_section("treasury.handoff_pending") == "treasury"
    assert event_section("shift.handover_sent") == "treasury"
    assert event_section("hr.payroll.paid") == "hr"
    assert event_section("unknown.thing") == "other"


def test_event_matches_section_all_and_specific():
    assert event_matches_section("hotel.laundry_order", "all") is True
    assert event_matches_section("hotel.laundry_order", "laundry") is True
    assert event_matches_section("hotel.laundry_order", "hotel") is False
    assert event_matches_section("order.created", "restaurant") is True
    assert section_label("laundry") == "المغسلة"

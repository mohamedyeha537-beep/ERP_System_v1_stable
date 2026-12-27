"""نسب الإشغال: حجوزات الفترة مقابل سعة الشقق العامة."""
from __future__ import annotations

from datetime import date


def occupancy_percent(occupied: float, capacity: float) -> float:
    """نسبة مئوية مقرّبة لخانة واحدة. السعة الصفرية تعيد 0."""
    cap = float(capacity or 0)
    if cap <= 0:
        return 0.0
    return round(float(occupied or 0) / cap * 100.0, 1)


def period_day_count(date_from: date, date_to: date) -> int:
    start, end = date_from, date_to
    if start > end:
        start, end = end, start
    return max(1, (end - start).days + 1)


def unique_occupied_room_nights(
    claims: list[tuple[int, int, date]],
    *,
    inventory_room_ids: set[int] | None = None,
) -> int:
    """ليلة واحدة للشقة حتى لو تداخل عليها أكثر من حجز. الشقق خارج المخزون لا تُحسب."""
    occupied: set[tuple[int, date]] = set()
    for _booking_id, room_id, night in claims:
        rid = int(room_id)
        if inventory_room_ids is not None and rid not in inventory_room_ids:
            continue
        occupied.add((rid, night))
    return len(occupied)


def live_occupied_apartment_count(db, *, property_id: int = 1) -> int:
    """عدد الشقق النشطة المشغولة الآن، لا عدد الحجوزات."""
    from sqlalchemy import func, select

    from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind
    from modules.hotel.models import HotelRoom

    return int(
        db.scalar(
            select(func.count(func.distinct(HotelBooking.room_id)))
            .select_from(HotelBooking)
            .join(HotelRoom, HotelRoom.id == HotelBooking.room_id)
            .where(
                HotelBooking.property_id == property_id,
                HotelBooking.record_kind == RecordKind.BOOKING,
                HotelBooking.booking_status == BookingStatus.CHECKED_IN,
                HotelBooking.room_id.is_not(None),
                HotelRoom.is_active.is_(True),
                HotelRoom.property_id == property_id,
            )
        )
        or 0
    )


def booking_occupancy_snapshot(
    *,
    occupied_room_nights: int,
    inventory: int,
    date_from: date,
    date_to: date,
    live_occupied: int = 0,
) -> dict[str, float | int]:
    days = period_day_count(date_from, date_to)
    rooms = max(0, int(inventory or 0))
    capacity = rooms * days
    booked_nights = max(0, int(occupied_room_nights or 0))
    live = max(0, int(live_occupied or 0))
    return {
        "period_days": days,
        "capacity_room_nights": capacity,
        "occupied_room_nights": booked_nights,
        "booking_occupancy_rate": occupancy_percent(booked_nights, capacity),
        "general_occupancy_rate": occupancy_percent(live, rooms),
        "live_occupied": live,
        "inventory": rooms,
    }

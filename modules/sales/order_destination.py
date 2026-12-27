"""وجهة تجهيز الطلب: طاولة / توصيل / خارجي / شقة."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session


def _enum_value(raw: Any, default: str) -> str:
    if raw is None:
        return default
    value = getattr(raw, "value", None)
    text = str(value if value is not None else raw).strip()
    return text or default


def _table_name(sale: Any) -> str:
    table = getattr(sale, "table", None)
    if table is not None:
        name = (getattr(table, "name_ar", None) or "").strip()
        if name:
            return name
    table_id = getattr(sale, "table_id", None)
    return str(table_id) if table_id else ""


def bind_sale_destination_room(sale: Any, room_id: int | None) -> None:
    """يثبّت رقم الشقة على المسودة حتى يظهر في المطبخ قبل قيد الحساب."""
    if sale is None or not hasattr(sale, "room_id"):
        return
    sale.room_id = int(room_id) if room_id else None


def room_number_for_sale(
    db: Session | None,
    sale: Any,
    *,
    room_id_hint: int | None = None,
) -> str | None:
    """رقم الشقة من القيد أو الحجز أو الشقة المثبتة على الطلب."""
    if sale is None:
        return None
    sale_id = getattr(sale, "id", None)
    if db is not None and sale_id:
        try:
            from modules.hotel.models import RoomCharge

            sid = int(sale_id)
            cached_map = db.info.get("_room_charge_by_sale")
            if isinstance(cached_map, dict) and sid in cached_map:
                charge = cached_map[sid]
            else:
                charge = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == sid))
            number = _room_number_from_charge(db, charge)
            if number:
                return number
        except (TypeError, ValueError, LookupError):
            pass
    room = getattr(sale, "room", None)
    if room is not None:
        number = str(getattr(room, "number", "") or "").strip()
        if number:
            return number
    room_id = getattr(sale, "room_id", None)
    number = _room_number_from_id(db, room_id)
    if number:
        return number
    booking_id = getattr(sale, "booking_id", None)
    if db is not None and booking_id:
        try:
            from modules.hotel.booking_models import HotelBooking

            booking = db.get(HotelBooking, int(booking_id))
            if booking is not None:
                number = _room_number_from_id(db, getattr(booking, "room_id", None))
                if number:
                    return number
        except (TypeError, ValueError, LookupError):
            pass
    return _room_number_from_id(db, room_id_hint)


def _room_number_from_charge(db: Session | None, charge: Any) -> str | None:
    if charge is None:
        return None
    room = getattr(charge, "room", None)
    number = str(getattr(room, "number", "") or "").strip() if room is not None else ""
    if number:
        return number
    return _room_number_from_id(db, getattr(charge, "room_id", None))


def _room_number_from_id(db: Session | None, room_id: Any) -> str | None:
    if db is None or not room_id:
        return None
    try:
        from modules.hotel.models import HotelRoom

        room = db.get(HotelRoom, int(room_id))
    except (TypeError, ValueError, LookupError):
        return None
    if room is None:
        return None
    number = str(getattr(room, "number", "") or "").strip()
    return number or None


def order_destination_label(
    sale: Any,
    db: Session | None = None,
    *,
    room_number: str | None = None,
    room_id_hint: int | None = None,
    audience: str = "kitchen",
) -> str:
    """نص الوجهة للمطبخ أو لفاتورة الزبون."""
    if sale is None:
        return ""
    kitchen = audience != "invoice"
    ctx = _enum_value(getattr(sale, "context_type", None), "TABLE")
    if ctx == "ROOM":
        number = (room_number or "").strip() or (
            room_number_for_sale(db, sale, room_id_hint=room_id_hint) or ""
        )
        if number:
            return (
                f"تجهيز للشقة رقم {number}" if kitchen else f"الطلب لشقة رقم {number}"
            )
        return "تجهيز للشقة" if kitchen else "الطلب لشقة"
    if ctx == "EXTERNAL":
        ext = _enum_value(getattr(sale, "external_order_type", None), "PICKUP")
        if ext == "DELIVERY":
            zone = (getattr(sale, "delivery_zone_name", None) or "").strip()
            if kitchen:
                return f"تجهيز للتوصيل — {zone}" if zone else "تجهيز للتوصيل"
            return f"الطلب توصيل — {zone}" if zone else "الطلب توصيل"
        return "تجهيز لطلب خارجي" if kitchen else "الطلب خارجي"
    name = _table_name(sale)
    if name:
        return f"تجهيز للطاولة: {name}" if kitchen else f"الطلب لطاولة {name}"
    return "تجهيز لطاولة" if kitchen else "الطلب لطاولة"

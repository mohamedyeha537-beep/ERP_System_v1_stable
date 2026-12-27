"""تسعير أحداث الفندق — قواعد فترة، شرائح ليلية، إعادة تسعير الحجوزات المفتوحة."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.hotel.booking_models import (
    BookingStatus,
    HotelAuditLog,
    HotelBooking,
    HotelPricingEvent,
    HotelPricingEventRate,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.stay_rate_slices import (
    collapse_night_rates,
    ensure_uniform_slice,
    expand_slices_to_night_rates,
    write_stay_rate_slices,
)

Q = Decimal("0.001")
OPEN_STATUSES = (
    BookingStatus.PENDING,
    BookingStatus.CONFIRMED,
    BookingStatus.CHECKED_IN,
)
PRICE_MODE_FIXED = "fixed"
PRICE_MODE_PERCENT = "percent"


class EventPricingError(Exception):
    pass


def _q(value: Decimal | str | float | int | None) -> Decimal:
    return Decimal(str(value or 0)).quantize(Q)


def list_pricing_events(
    db: Session, *, only_active: bool | None = None
) -> list[HotelPricingEvent]:
    stmt = (
        select(HotelPricingEvent)
        .options(selectinload(HotelPricingEvent.rates))
        .order_by(HotelPricingEvent.date_from.desc(), HotelPricingEvent.id.desc())
    )
    if only_active is True:
        stmt = stmt.where(HotelPricingEvent.is_active.is_(True))
    elif only_active is False:
        stmt = stmt.where(HotelPricingEvent.is_active.is_(False))
    return list(db.scalars(stmt).all())


def get_pricing_event(db: Session, event_id: int) -> HotelPricingEvent | None:
    return db.scalar(
        select(HotelPricingEvent)
        .options(selectinload(HotelPricingEvent.rates))
        .where(HotelPricingEvent.id == int(event_id))
    )


def active_events_covering_night(
    db: Session, *, night: date, property_id: int = 1
) -> list[HotelPricingEvent]:
    cache = db.info.setdefault("_hotel_events_by_night", {})
    key = (int(property_id), night.isoformat())
    hit = cache.get(key)
    if hit is not None:
        return hit
    rows = list(
        db.scalars(
            select(HotelPricingEvent)
            .options(selectinload(HotelPricingEvent.rates))
            .where(
                HotelPricingEvent.is_active.is_(True),
                HotelPricingEvent.property_id == int(property_id),
                HotelPricingEvent.date_from <= night,
                HotelPricingEvent.date_to >= night,
            )
        ).all()
    )
    cache[key] = rows
    return rows


def _rate_row_for_type(
    event: HotelPricingEvent, room_type_id: int
) -> HotelPricingEventRate | None:
    for row in event.rates or []:
        if int(row.room_type_id) == int(room_type_id):
            return row
    return None


def event_rate_for_room_type(
    event: HotelPricingEvent,
    *,
    room_type_id: int,
    base_price: Decimal,
    room_nightly: Decimal | None = None,
) -> Decimal | None:
    """يحسب سعر الليلة من صف الحدث.

    - fixed: مبلغ الحدث لليلة (يسري على كل شقق النوع، بما فيها ذات السعر اليدوي).
    - percent: نسبة على سعر الشقة اليدوي إن وُجد، وإلا على أساسي النوع.
    """
    row = _rate_row_for_type(event, room_type_id)
    if row is None:
        return None
    mode = (row.price_mode or PRICE_MODE_FIXED).strip().lower()
    value = _q(row.price_value)
    if mode == PRICE_MODE_PERCENT:
        anchor = (
            _q(room_nightly)
            if room_nightly is not None and _q(room_nightly) > 0
            else _q(base_price)
        )
        if anchor <= 0:
            return None
        return (anchor * value / Decimal("100")).quantize(Q)
    return value if value > 0 else None


def room_type_live_prices(db: Session) -> dict[int, dict[str, Any]]:
    """أسعار الشقق الفعلية لكل نوع: قائمة مميزة + السعر الأكثر شيوعاً للاقتراح."""
    from modules.hotel.models import HotelRoom

    rooms = list(
        db.scalars(
            select(HotelRoom).where(
                HotelRoom.is_active.is_(True),
                HotelRoom.room_type_id.is_not(None),
            )
        ).all()
    )
    by_type: dict[int, list[Decimal]] = {}
    for room in rooms:
        tid = int(room.room_type_id)
        if room.nightly_price is None:
            continue
        price = _q(room.nightly_price)
        if price <= 0:
            continue
        by_type.setdefault(tid, []).append(price)

    out: dict[int, dict[str, Any]] = {}
    for tid, prices in by_type.items():
        counts: dict[Decimal, int] = {}
        for p in prices:
            counts[p] = counts.get(p, 0) + 1
        uniq = sorted(counts.keys())
        suggested = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
        out[tid] = {
            "prices": [str(p) for p in uniq],
            "suggested": suggested,
            "room_count": len(prices),
        }
    return out


def highest_event_rate_for_night(
    db: Session,
    *,
    room_type_id: int,
    night: date,
    base_price: Decimal | None = None,
    room_nightly: Decimal | None = None,
    property_id: int = 1,
) -> Decimal | None:
    """أعلى سعر حدث ينطبق على الليلة. None إن لا يوجد حدث مناسب."""
    rt = None
    if base_price is None:
        rt = db.get(HotelRoomType, room_type_id)
        if rt is None:
            return None
    base = _q(base_price if base_price is not None else rt.base_price)
    prop = int(
        (getattr(rt, "property_id", None) if rt is not None else None)
        or property_id
        or 1
    )
    best: Decimal | None = None
    for event in active_events_covering_night(db, night=night, property_id=prop):
        priced = event_rate_for_room_type(
            event,
            room_type_id=room_type_id,
            base_price=base,
            room_nightly=room_nightly,
        )
        if priced is None:
            continue
        if best is None or priced > best:
            best = priced
    return best


def event_skips_manual_rooms(event: HotelPricingEvent, room_type_id: int) -> bool:
    """تنبيه الأدمن: سعر ثابت لحدث لن يمسّ الشقق ذات السعر اليدوي."""
    row = _rate_row_for_type(event, room_type_id)
    if row is None:
        return False
    mode = (row.price_mode or PRICE_MODE_FIXED).strip().lower()
    return mode != PRICE_MODE_PERCENT


def save_pricing_event(
    db: Session,
    *,
    event_id: int | None,
    name_ar: str,
    date_from: date,
    date_to: date,
    is_active: bool,
    notes: str | None,
    rates: list[dict[str, Any]],
    property_id: int = 1,
    user_id: int | None = None,
    reprice_open: bool = True,
) -> tuple[HotelPricingEvent, dict[str, Any]]:
    name = (name_ar or "").strip()
    if not name:
        raise EventPricingError("اسم الحدث مطلوب.")
    if date_to < date_from:
        raise EventPricingError("تاريخ النهاية يجب أن يكون بعد البداية أو مساوياً لها.")

    if event_id:
        event = get_pricing_event(db, event_id)
        if event is None:
            raise EventPricingError("الحدث غير موجود.")
    else:
        event = HotelPricingEvent(property_id=int(property_id))
        db.add(event)

    event.name_ar = name
    event.date_from = date_from
    event.date_to = date_to
    event.is_active = bool(is_active)
    event.notes = (notes or "").strip() or None
    event.updated_at = datetime.now(timezone.utc)
    db.flush()

    existing = {int(r.room_type_id): r for r in list(event.rates or [])}
    seen: set[int] = set()
    for raw in rates:
        try:
            rt_id = int(raw.get("room_type_id") or 0)
        except (TypeError, ValueError):
            continue
        if rt_id <= 0 or rt_id in seen:
            continue
        mode = str(raw.get("price_mode") or PRICE_MODE_FIXED).strip().lower()
        if mode not in (PRICE_MODE_FIXED, PRICE_MODE_PERCENT):
            mode = PRICE_MODE_FIXED
        try:
            value = _q(raw.get("price_value"))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if value <= 0:
            # حذف الصف إن وُجد سابقاً وترك الحقل فارغاً
            old = existing.pop(rt_id, None)
            if old is not None:
                db.delete(old)
            continue
        seen.add(rt_id)
        row = existing.pop(rt_id, None)
        if row is None:
            row = HotelPricingEventRate(event_id=event.id, room_type_id=rt_id)
            db.add(row)
        row.price_mode = mode
        row.price_value = value
    for leftover in existing.values():
        db.delete(leftover)
    db.flush()
    db.refresh(event)
    from modules.hotel.pricing import invalidate_hotel_pricing_cache

    invalidate_hotel_pricing_cache(db)

    summary: dict[str, Any] = {
        "repriced": 0,
        "skipped_manual": 0,
        "unchanged": 0,
        "manual_warnings": [],
    }
    if reprice_open and event.is_active:
        summary = reprice_open_stays_for_event(db, event, user_id=user_id)
    return event, summary


def set_pricing_event_active(
    db: Session,
    event_id: int,
    *,
    active: bool,
    user_id: int | None = None,
) -> tuple[HotelPricingEvent, dict[str, Any]]:
    event = get_pricing_event(db, event_id)
    if event is None:
        raise EventPricingError("الحدث غير موجود.")
    event.is_active = bool(active)
    event.updated_at = datetime.now(timezone.utc)
    db.flush()
    from modules.hotel.pricing import invalidate_hotel_pricing_cache

    invalidate_hotel_pricing_cache(db)
    summary: dict[str, Any] = {
        "repriced": 0,
        "skipped_manual": 0,
        "unchanged": 0,
        "manual_warnings": [],
    }
    if event.is_active:
        summary = reprice_open_stays_for_event(db, event, user_id=user_id)
    return event, summary


def delete_pricing_event(
    db: Session, event_id: int, *, user_id: int | None = None
) -> dict[str, Any]:
    """يعيد تسعير الحجوزات المفتوحة بعد تعطيل الحدث ثم يحذفه."""
    event = get_pricing_event(db, event_id)
    if event is None:
        raise EventPricingError("الحدث غير موجود.")
    was_active = bool(event.is_active)
    event.is_active = False
    db.flush()
    from modules.hotel.pricing import invalidate_hotel_pricing_cache

    invalidate_hotel_pricing_cache(db)
    summary: dict[str, Any] = {
        "repriced": 0,
        "skipped_manual": 0,
        "unchanged": 0,
        "manual_warnings": [],
    }
    if was_active:
        summary = reprice_open_stays_for_event(
            db,
            event,
            user_id=user_id,
        )
    db.delete(event)
    db.flush()
    return summary


def _booking_billing_start(booking: HotelBooking) -> date:
    return booking.first_chargeable_night or booking.check_in


def _booking_room_nightly(db: Session, booking: HotelBooking) -> Decimal | None:
    from modules.hotel.models import HotelRoom

    if not booking.room_id:
        return None
    room = db.get(HotelRoom, booking.room_id)
    if room is None or room.nightly_price is None:
        return None
    rp = _q(room.nightly_price)
    return rp if rp > 0 else None


def night_rate_for_booking_date(
    db: Session,
    booking: HotelBooking,
    night: date,
) -> Decimal:
    """سعر ليلة واحدة لحجز (يشمل أحداث + قواعد نوع الشقة / سعر يدوي)."""
    from modules.hotel.pricing import nightly_rate_for_date

    if not booking.room_type_id:
        return Decimal("0")
    return nightly_rate_for_date(
        db,
        room_type_id=int(booking.room_type_id),
        night=night,
        room_nightly=_booking_room_nightly(db, booking),
    )


def build_stay_night_rates(
    db: Session,
    *,
    room_type_id: int,
    check_in: date,
    check_out: date,
    room_nightly: Decimal | None = None,
    override_rate: Decimal | None = None,
) -> list[Decimal]:
    """قائمة سعر لكل ليلة تقويمية من check_in حتى قبل check_out."""
    from datetime import timedelta

    from modules.hotel.pricing import nightly_rate_for_date

    if check_out <= check_in:
        nights = 1
        end = check_in + timedelta(days=1)
    else:
        nights = (check_out - check_in).days
        end = check_out
    if override_rate is not None and _q(override_rate) > 0:
        return [_q(override_rate)] * max(1, nights)

    rates: list[Decimal] = []
    d = check_in
    while d < end:
        rates.append(
            nightly_rate_for_date(
                db,
                room_type_id=room_type_id,
                night=d,
                room_nightly=room_nightly,
            )
        )
        d += timedelta(days=1)
    return rates


def reprice_open_stays_for_event(
    db: Session,
    event: HotelPricingEvent,
    *,
    user_id: int | None = None,
) -> dict[str, Any]:
    """يعيد تسعير الليالي من بداية الحدث فصاعداً للحجوزات المفتوحة المتقاطعة."""
    summary: dict[str, Any] = {
        "repriced": 0,
        "skipped_manual": 0,
        "unchanged": 0,
        "manual_warnings": [],
    }
    bookings = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.record_kind == RecordKind.BOOKING,
                HotelBooking.booking_status.in_(OPEN_STATUSES),
                HotelBooking.check_out > event.date_from,
                HotelBooking.check_in <= event.date_to,
            )
        ).all()
    )
    for booking in bookings:
        result = reprice_booking_remaining_nights(
            db,
            booking,
            reprice_from=event.date_from,
            event=event,
            user_id=user_id,
            reason=f"إعادة تسعير بسبب حدث: {event.name_ar}",
        )
        if result == "repriced":
            summary["repriced"] += 1
        elif result == "skipped_manual":
            summary["skipped_manual"] += 1
            summary["manual_warnings"].append(
                {
                    "booking_id": booking.id,
                    "reference": booking.reference,
                    "room_id": booking.room_id,
                }
            )
        else:
            summary["unchanged"] += 1
    return summary


def reprice_booking_remaining_nights(
    db: Session,
    booking: HotelBooking,
    *,
    reprice_from: date,
    event: HotelPricingEvent | None = None,
    user_id: int | None = None,
    reason: str = "إعادة تسعير ليالٍ متبقية",
) -> str:
    """
    يثبت الليالي قبل reprice_from، ويعيد حساب الباقي بالمحرك الحالي.
    يُبقي discount_amount كما هو.
    يرجع: repriced | unchanged | skipped_manual
    """
    billing_start = _booking_billing_start(booking)
    check_out = booking.check_out
    if check_out <= billing_start:
        check_out_eff = billing_start
        total_nights = 1
    else:
        check_out_eff = check_out
        total_nights = max(0, (check_out_eff - billing_start).days)
    if total_nights <= 0:
        return "unchanged"

    if not booking.room_type_id:
        return "unchanged"

    cut = max(reprice_from, billing_start)
    if cut >= check_out_eff and total_nights > 1:
        return "unchanged"
    prefix_nights = max(0, (cut - billing_start).days)
    if total_nights == 1 and cut > billing_start:
        return "unchanged"

    from datetime import timedelta

    old_slices = ensure_uniform_slice(booking)
    old_rates = expand_slices_to_night_rates(old_slices, total_nights)
    old_acc = _q(booking.accommodation_total)
    old_dump = getattr(booking, "stay_rate_slices", None)

    new_rates: list[Decimal] = list(old_rates[:prefix_nights]) if prefix_nights > 0 else []
    d = billing_start + timedelta(days=prefix_nights)
    while len(new_rates) < total_nights:
        night = d if d < check_out_eff else billing_start + timedelta(days=len(new_rates))
        new_rates.append(night_rate_for_booking_date(db, booking, night))
        d += timedelta(days=1)
    new_rates = new_rates[:total_nights]

    parts = collapse_night_rates(new_rates)
    if not parts:
        return "unchanged"
    new_acc = write_stay_rate_slices(booking, parts)
    # الخصم يبقى ثابتاً — لا نمسّه
    if new_acc == old_acc and (getattr(booking, "stay_rate_slices", None) or "") == (
        old_dump or ""
    ):
        return "unchanged"

    db.add(
        HotelAuditLog(
            entity_type="booking",
            entity_id=int(booking.id),
            action="event_reprice",
            field_name="stay_rate_slices",
            old_value=old_dump,
            new_value=getattr(booking, "stay_rate_slices", None),
            reason=reason,
            user_id=user_id,
        )
    )
    db.flush()
    return "repriced"


def manual_room_warnings_for_event(
    db: Session, event: HotelPricingEvent
) -> list[dict[str, Any]]:
    """معلومات أسعار الشقق تحت أنواع الحدث (للعرض في الأدمن)."""
    live = room_type_live_prices(db)
    warnings: list[dict[str, Any]] = []
    for row in event.rates or []:
        info = live.get(int(row.room_type_id))
        if not info:
            continue
        warnings.append(
            {
                "room_type_id": int(row.room_type_id),
                "prices": info["prices"],
                "room_count": info["room_count"],
            }
        )
    return warnings

"""تسعير الإقامة — أحداث، أسعار أساسية، وقواعد نهاية الأسبوع."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import HotelPricingRule, HotelRatePlan, HotelRoomType

Q = Decimal("0.001")

_PRICING_CACHE_KEYS = (
    "_nightly_rate_for_date",
    "_hotel_rate_plans",
    "_hotel_pricing_rules",
    "_hotel_events_by_night",
)


def invalidate_hotel_pricing_cache(db: Session) -> None:
    """يمسح كاش تسعير الجلسة بعد حفظ حدث/خطة حتى لا يُعاد سعر قديم."""
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return
    for key in _PRICING_CACHE_KEYS:
        info.pop(key, None)


def nightly_rate_for_date(
    db: Session,
    *,
    room_type_id: int,
    night: date,
    room_nightly: Decimal | None = None,
) -> Decimal:
    """سعر الليلة: حدث (أعلى سعر) ثم قاعدة تاريخ/يوم أسبوع ثم الأساسي.

    room_nightly: إن وُجد سعر يدوي للشقة، أحداث النسبة تُطبَّق عليه؛
    أحداث المبلغ الثابت لا تمسّه (يُرجع السعر اليدوي).
    """
    cache = db.info.setdefault("_nightly_rate_for_date", {})
    cache_key = (
        int(room_type_id),
        night.isoformat(),
        str(room_nightly) if room_nightly is not None else "",
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return hit
    rt = db.get(HotelRoomType, room_type_id)
    if rt is None:
        cache[cache_key] = Decimal("0")
        return cache[cache_key]
    base = Decimal(str(rt.base_price or 0))
    manual = None
    if room_nightly is not None:
        rp = Decimal(str(room_nightly)).quantize(Q)
        if rp > 0:
            manual = rp

    from modules.hotel.event_pricing import highest_event_rate_for_night

    event_rate = highest_event_rate_for_night(
        db,
        room_type_id=room_type_id,
        night=night,
        base_price=base,
        room_nightly=manual,
        property_id=int(getattr(rt, "property_id", None) or 1),
    )
    result: Decimal
    if event_rate is not None:
        result = event_rate
    elif manual is not None:
        result = manual
    else:
        plan_cache = db.info.setdefault("_hotel_rate_plans", {})
        plans = plan_cache.get(int(room_type_id))
        if plans is None:
            plans = list(
                db.scalars(
                    select(HotelRatePlan).where(
                        HotelRatePlan.room_type_id == room_type_id,
                        HotelRatePlan.is_active.is_(True),
                    )
                ).all()
            )
            plan_cache[int(room_type_id)] = plans
        if not plans:
            result = base.quantize(Q)
        else:
            plan = plans[0]
            dow = night.weekday()
            rule_cache = db.info.setdefault("_hotel_pricing_rules", {})
            rules = rule_cache.get(int(plan.id))
            if rules is None:
                rules = list(
                    db.scalars(
                        select(HotelPricingRule).where(
                            HotelPricingRule.rate_plan_id == plan.id,
                            HotelPricingRule.is_active.is_(True),
                        )
                    ).all()
                )
                rule_cache[int(plan.id)] = rules
            result = Decimal(str(plan.base_price or base)).quantize(Q)
            for rule in rules:
                if rule.date_from and rule.date_to:
                    if rule.date_from <= night <= rule.date_to:
                        result = Decimal(str(rule.price)).quantize(Q)
                        break
                if rule.day_of_week is not None and int(rule.day_of_week) == dow:
                    result = Decimal(str(rule.price)).quantize(Q)
                    break
    cache[cache_key] = result
    return result


def nightly_rate_for_stay(
    db: Session, *, room_type_id: int, check_in: date, check_out: date
) -> Decimal:
    """متوسط السعر الليلي للإقامة (للعرض السريع)."""
    nights = max(1, (check_out - check_in).days)
    total = Decimal("0")
    d = check_in
    for _ in range(nights):
        total += nightly_rate_for_date(db, room_type_id=room_type_id, night=d)
        d += timedelta(days=1)
    return (total / nights).quantize(Decimal("0.001"))


def accommodation_total(
    db: Session,
    *,
    room_type_id: int,
    check_in: date,
    check_out: date,
    arrival_at=None,
    departure_at=None,
    first_chargeable_night: date | None = None,
) -> Decimal:
    from modules.hotel.checkin_stay import billable_night_units

    start = first_chargeable_night or check_in
    units = billable_night_units(
        db,
        check_in=check_in,
        check_out=check_out,
        arrival_at=arrival_at,
        departure_at=departure_at,
        first_chargeable_night=start,
    )
    if units <= 0:
        return Decimal("0")
    # ليالٍ تقويمية كاملة: سعر كل ليلة حسب تاريخ الليلة المحسوب
    calendar = max(0, (check_out - start).days)
    if calendar >= 1 and units == Decimal(calendar):
        total = Decimal("0")
        d = start
        while d < check_out:
            total += nightly_rate_for_date(db, room_type_id=room_type_id, night=d)
            d += timedelta(days=1)
        return total.quantize(Decimal("0.001"))
    rate = nightly_rate_for_date(db, room_type_id=room_type_id, night=start)
    return (rate * units).quantize(Decimal("0.001"))


def accommodation_segment_for_room(
    db: Session,
    *,
    room: "HotelRoom | None" = None,
    room_type_id: int | None = None,
    seg_in: date,
    seg_out: date,
    arrival_at=None,
    departure_at=None,
) -> Decimal:
    """إجمالي إقامة لقطعة من التواريخ — يدعم سعر الشقة المخصص أو نوع الشقة."""
    from modules.hotel.checkin_stay import billable_night_units

    if seg_out < seg_in:
        return Decimal("0")
    units = billable_night_units(
        db,
        check_in=seg_in,
        check_out=seg_out,
        arrival_at=arrival_at,
        departure_at=departure_at,
        first_chargeable_night=seg_in,
    )
    if units <= 0:
        return Decimal("0")
    rt_id = (room.room_type_id if room is not None else None) or room_type_id
    room_manual = None
    if room is not None and room.nightly_price is not None:
        rp = Decimal(str(room.nightly_price)).quantize(Q)
        if rp > 0:
            room_manual = rp
    if rt_id:
        calendar = max(0, (seg_out - seg_in).days)
        if calendar >= 1 and units == Decimal(calendar):
            total = Decimal("0")
            d = seg_in
            while d < seg_out:
                total += nightly_rate_for_date(
                    db,
                    room_type_id=int(rt_id),
                    night=d,
                    room_nightly=room_manual,
                )
                d += timedelta(days=1)
            return total.quantize(Q)
        rate = nightly_rate_for_date(
            db,
            room_type_id=int(rt_id),
            night=seg_in,
            room_nightly=room_manual,
        )
        return (rate * units).quantize(Q)
    if room_manual is not None:
        return (room_manual * units).quantize(Q)
    return Decimal("0")


def room_can_be_priced(
    db: Session,
    room,
    *,
    seg_in: date,
    seg_out: date,
) -> bool:
    """هل الشقة قابلة للتسعير (سعر مخصص أو نوع شقة)؟

    ملاحظة: فترة فارغة (seg_out <= seg_in) شائعة عند نقل نزيل في يوم المغادرة
    ولا تعني أن الشقة بلا سعر — يكفي وجود سعر ليلة أو نوع مسعّر.
    """
    if room is None or not getattr(room, "is_active", True):
        return False
    rp = Decimal(str(getattr(room, "nightly_price", None) or 0))
    if rp > 0:
        return True
    rt_id = getattr(room, "room_type_id", None)
    if not rt_id:
        return False
    if seg_out <= seg_in:
        # لا ليالٍ متبقية — تحقق من أن النوع نفسه له سعر أساسي
        rt = db.get(HotelRoomType, int(rt_id))
        return rt is not None and Decimal(str(rt.base_price or 0)) > Decimal("0")
    return accommodation_segment_for_room(
        db,
        room=room,
        room_type_id=int(rt_id),
        seg_in=seg_in,
        seg_out=seg_out,
    ) > Decimal("0.0005")

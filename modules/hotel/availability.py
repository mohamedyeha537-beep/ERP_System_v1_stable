"""توفر الشقق وأنواعها حسب التاريخ."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import (
    BookingStatus,
    HotelBooking,
    HotelRoomType,
    RecordKind,
    RoomPhysicalStatus,
)
from modules.hotel.models import HotelRoom


BLOCKING_STATUSES = (BookingStatus.CONFIRMED, BookingStatus.CHECKED_IN)
OPEN_STAY_STATUSES = (
    BookingStatus.PENDING,
    BookingStatus.CONFIRMED,
    BookingStatus.CHECKED_IN,
)
UNAVAILABLE_ROOM_STATUSES = (
    RoomPhysicalStatus.MAINTENANCE,
    RoomPhysicalStatus.OUT_OF_SERVICE,
    RoomPhysicalStatus.BLOCKED,
)
# لا تُعرَض للحجز/الإيجار حتى تُحرَّر من التنظيف أو الصيانة
NOT_RENTABLE_STATUSES = UNAVAILABLE_ROOM_STATUSES + (
    RoomPhysicalStatus.DIRTY,
    RoomPhysicalStatus.CLEANING,
    RoomPhysicalStatus.OCCUPIED,
)


def occupancy_checkout(check_in: date, check_out: date) -> date:
    """نهاية فترة الإشغال (حصرية): إقامة يومية check_in==check_out تحتل ليلة الوصول."""
    if check_out is None or check_in is None:
        return check_out or check_in
    if check_out <= check_in:
        return check_in + timedelta(days=1)
    return check_out


def is_room_rentable(room: HotelRoom) -> bool:
    """جاهزة للاستخدام الفوري (تسكين/تأجير اليوم) — مشغولة أو للتنظيف = لا."""
    return bool(room.is_active) and room.physical_status not in NOT_RENTABLE_STATUSES


def room_allows_date_booking(room: HotelRoom) -> bool:
    """قابلة لحجز بتواريخ مستقبلية حتى لو مشغولة الآن.

    يُرفض فقط غير النشط / صيانة / خارج الخدمة / محجوبة.
    منع التداخل مع الإقامة الحالية يتم عبر فحص تعارض التواريخ.
    """
    return bool(room.is_active) and room.physical_status not in UNAVAILABLE_ROOM_STATUSES


def booking_covers_calendar_day(check_in: date, check_out: date, day: date) -> bool:
    """هل يغطي الحجز هذا اليوم؟ إقامة يومية تحتل يوم الوصول حتى لو check_out==check_in."""
    if check_in is None or day is None:
        return False
    if check_in > day:
        return False
    return occupancy_checkout(check_in, check_out) > day


def _sql_booking_covers_day(day: date):
    """شرط SQL مطابق لـ booking_covers_calendar_day (إقامة يومية + ليلي)."""
    from sqlalchemy import and_, or_

    return and_(
        HotelBooking.check_in <= day,
        or_(
            HotelBooking.check_out > day,
            and_(
                HotelBooking.check_out <= HotelBooking.check_in,
                HotelBooking.check_in == day,
            ),
        ),
    )


def normalize_stay_hhmm(raw: str | None) -> str | None:
    """HH:MM أو None إن كان فارغاً/غير صالح."""
    text = (raw or "").strip()
    if not text:
        return None
    parts = text.replace(".", ":").split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except (TypeError, ValueError, IndexError):
        return None
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _hhmm_to_time(raw: str) -> time:
    h, m = raw.split(":", 1)
    return time(int(h), int(m))


def stay_interval(
    check_in: date,
    check_out: date,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
) -> tuple[datetime, datetime]:
    """فترة الإشغال نصف مفتوحة [start, end).

    مع ساعات صالحة: نافذة زمنية دقيقة (حجزان بنفس اليوم بساعات غير متداخلة لا يتعارضان).
    بدون ساعات: إشغال يوم كامل من تاريخ الوصول حتى occupancy_checkout.
    """
    cin = normalize_stay_hhmm(check_in_time)
    cout = normalize_stay_hhmm(check_out_time)
    if cin and cout:
        start = datetime.combine(check_in, _hhmm_to_time(cin))
        end_day = check_out if check_out >= check_in else check_in
        end = datetime.combine(end_day, _hhmm_to_time(cout))
        if end <= start:
            # نافذة غير صالحة — لا تُوسَّع تلقائياً؛ التداخل يُعتبر فارغاً
            end = start
        return start, end
    start = datetime.combine(check_in, time.min)
    end = datetime.combine(occupancy_checkout(check_in, check_out), time.min)
    return start, end


def stay_intervals_overlap(
    a_in: date,
    a_out: date,
    b_in: date,
    b_out: date,
    *,
    a_in_time: str | None = None,
    a_out_time: str | None = None,
    b_in_time: str | None = None,
    b_out_time: str | None = None,
) -> bool:
    a0, a1 = stay_interval(a_in, a_out, a_in_time, a_out_time)
    b0, b1 = stay_interval(b_in, b_out, b_in_time, b_out_time)
    if a1 <= a0 or b1 <= b0:
        return False
    return a0 < b1 and b0 < a1


@dataclass(frozen=True)
class AvailabilityResult:
    room_type_id: int
    room_type_name: str
    available_count: int
    base_price: Decimal
    total_price: Decimal


def _nights(check_in: date, check_out: date) -> int:
    return max(0, (check_out - check_in).days)


def bookings_overlap_stmt(
    *,
    room_id: int | None = None,
    room_type_id: int | None = None,
    check_in: date,
    check_out: date,
    exclude_booking_id: int | None = None,
):
    from sqlalchemy import and_, or_

    # الطلب يستخدم نهاية إشغال حصرية (إقامة يومية = ليلة واحدة)
    req_out = occupancy_checkout(check_in, check_out)
    stmt = select(HotelBooking).where(
        HotelBooking.booking_status.in_(BLOCKING_STATUSES),
        HotelBooking.check_in < req_out,
        # حجز عادي: check_out > طلب.check_in
        # إقامة يومية (check_out <= check_in): تحتل يوم الوصول
        or_(
            HotelBooking.check_out > check_in,
            and_(
                HotelBooking.check_out <= HotelBooking.check_in,
                HotelBooking.check_in >= check_in,
                HotelBooking.check_in < req_out,
            ),
        ),
    )
    if room_id is not None:
        stmt = stmt.where(HotelBooking.room_id == room_id)
    if room_type_id is not None:
        stmt = stmt.where(HotelBooking.room_type_id == room_type_id)
    if exclude_booking_id is not None:
        stmt = stmt.where(HotelBooking.id != exclude_booking_id)
    return stmt


def first_room_conflict(
    db: Session,
    *,
    room_id: int,
    check_in: date,
    check_out: date,
    exclude_booking_id: int | None = None,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
) -> HotelBooking | None:
    candidates = list(
        db.scalars(
            bookings_overlap_stmt(
                room_id=room_id,
                check_in=check_in,
                check_out=check_out,
                exclude_booking_id=exclude_booking_id,
            ).order_by(HotelBooking.check_in.asc(), HotelBooking.id.asc())
        ).all()
    )
    req_in_t = normalize_stay_hhmm(check_in_time)
    req_out_t = normalize_stay_hhmm(check_out_time)
    for other in candidates:
        other_in_t = normalize_stay_hhmm(getattr(other, "check_in_time", None))
        other_out_t = normalize_stay_hhmm(getattr(other, "check_out_time", None))
        if stay_intervals_overlap(
            check_in,
            check_out,
            other.check_in,
            other.check_out,
            a_in_time=req_in_t,
            a_out_time=req_out_t,
            b_in_time=other_in_t,
            b_out_time=other_out_t,
        ):
            return other
    return None


def has_room_conflict(
    db: Session,
    *,
    room_id: int,
    check_in: date,
    check_out: date,
    exclude_booking_id: int | None = None,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
) -> bool:
    return first_room_conflict(
        db,
        room_id=room_id,
        check_in=check_in,
        check_out=check_out,
        exclude_booking_id=exclude_booking_id,
        check_in_time=check_in_time,
        check_out_time=check_out_time,
    ) is not None


@dataclass(frozen=True)
class RoomStayAvailability:
    """توفر الشقة لفترة مطلوبة — مع تاريخ الإتاحة إن كانت محجوزة."""

    full_stay_ok: bool
    available_from: date | None
    occupied_until: date | None
    status_key: str
    status_label: str


def room_stay_availability(
    db: Session,
    *,
    room_id: int,
    check_in: date,
    check_out: date,
    exclude_booking_id: int | None = None,
) -> RoomStayAvailability:
    """
    إن كانت الفترة محجوزة يُرجع أقرب تاريخ يمكن بدء إقامة بنفس المدة بعده.
    """
    if check_out <= check_in:
        return RoomStayAvailability(
            full_stay_ok=False,
            available_from=None,
            occupied_until=None,
            status_key="invalid",
            status_label="تواريخ غير صالحة",
        )
    nights = max(1, (check_out - check_in).days)
    conflict = first_room_conflict(
        db,
        room_id=room_id,
        check_in=check_in,
        check_out=check_out,
        exclude_booking_id=exclude_booking_id,
    )
    if conflict is None:
        return RoomStayAvailability(
            full_stay_ok=True,
            available_from=check_in,
            occupied_until=None,
            status_key="available",
            status_label="متاحة طوال فترة الإقامة",
        )

    occupied_until = conflict.check_out
    candidate = conflict.check_out
    # نتخطى الحجوزات المتتالية حتى نجد نافذة بطول الإقامة المطلوبة
    for _ in range(40):
        end = candidate + timedelta(days=nights)
        nxt = first_room_conflict(
            db,
            room_id=room_id,
            check_in=candidate,
            check_out=end,
            exclude_booking_id=exclude_booking_id,
        )
        if nxt is None:
            return RoomStayAvailability(
                full_stay_ok=False,
                available_from=candidate,
                occupied_until=occupied_until,
                status_key="booked",
                status_label=f"محجوزة لهذه الفترة — متاحة من {candidate.isoformat()}",
            )
        if nxt.check_out <= candidate:
            break
        occupied_until = nxt.check_out
        candidate = nxt.check_out

    return RoomStayAvailability(
        full_stay_ok=False,
        available_from=occupied_until,
        occupied_until=occupied_until,
        status_key="booked",
        status_label=f"محجوزة — أقرب إتاحة من {occupied_until.isoformat()}"
        if occupied_until
        else "محجوزة حالياً",
    )


@dataclass
class RoomAvailabilityIndex:
    """فهرس حجوزات ليوم واحد — يمنع N+1 على لوحة الشقق."""

    checked_in_by_room: dict[int, HotelBooking]
    confirmed_covering_by_room: dict[int, HotelBooking]
    open_covering_by_room: dict[int, HotelBooking]
    future_blocking_by_room: dict[int, list[HotelBooking]]


def build_room_availability_index(
    bookings: list[HotelBooking],
    *,
    day: date,
) -> RoomAvailabilityIndex:
    checked_in_by_room: dict[int, HotelBooking] = {}
    confirmed_covering_by_room: dict[int, HotelBooking] = {}
    open_covering_by_room: dict[int, HotelBooking] = {}
    future_blocking_by_room: dict[int, list[HotelBooking]] = {}

    for b in bookings:
        rid = int(b.room_id) if b.room_id else 0
        if not rid:
            continue
        st = b.booking_status
        if st == BookingStatus.CHECKED_IN:
            prev = checked_in_by_room.get(rid)
            if prev is None or int(b.id) > int(prev.id):
                checked_in_by_room[rid] = b
        covers = booking_covers_calendar_day(b.check_in, b.check_out, day)
        if covers and st == BookingStatus.CONFIRMED:
            prev = confirmed_covering_by_room.get(rid)
            if prev is None or int(b.id) > int(prev.id):
                confirmed_covering_by_room[rid] = b
        if covers and st in (BookingStatus.PENDING, BookingStatus.CONFIRMED):
            prev = open_covering_by_room.get(rid)
            prefer_confirmed = st == BookingStatus.CONFIRMED
            prev_confirmed = (
                prev is not None and prev.booking_status == BookingStatus.CONFIRMED
            )
            if prev is None or (prefer_confirmed and not prev_confirmed) or (
                prefer_confirmed == prev_confirmed and int(b.id) > int(prev.id)
            ):
                open_covering_by_room[rid] = b
        if st in BLOCKING_STATUSES and b.check_in is not None:
            future_blocking_by_room.setdefault(rid, []).append(b)

    for rid, rows in future_blocking_by_room.items():
        rows.sort(key=lambda x: (x.check_in, int(x.id)))
        future_blocking_by_room[rid] = rows

    return RoomAvailabilityIndex(
        checked_in_by_room=checked_in_by_room,
        confirmed_covering_by_room=confirmed_covering_by_room,
        open_covering_by_room=open_covering_by_room,
        future_blocking_by_room=future_blocking_by_room,
    )


def blocking_booking_on_date(
    db: Session,
    room_id: int,
    day: date,
    *,
    index: RoomAvailabilityIndex | None = None,
) -> HotelBooking | None:
    """حجز يمنع الإيجار في يوم محدد (مؤكّد أو مسكّن ضمن فترة الإقامة).

    للنزيل المسجّل دخوله: يمنع أيام فترة الحجز، وأيام التأخر عن المغادرة حتى check-out الفعلي.
    الأيام بعد فترة الحجز (مستقبلاً) تبقى قابلة للحجز المسبق.
    للحجز المؤكد: الفترة نصف مفتوحة [وصول، مغادرة) — وإقامة يومية تحتل يوم الوصول.
    """
    checked_in = checked_in_booking_for_room(db, room_id, index=index)
    if checked_in is not None and checked_in.check_in <= day:
        if booking_covers_calendar_day(checked_in.check_in, checked_in.check_out, day):
            return checked_in
        # تجاوز موعد المغادرة دون check-out: يمنع اليوم وما قبله فقط
        if day <= date.today():
            return checked_in
    if index is not None:
        return index.confirmed_covering_by_room.get(int(room_id))
    return db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == room_id,
            HotelBooking.booking_status == BookingStatus.CONFIRMED,
            _sql_booking_covers_day(day),
        )
        .order_by(HotelBooking.id.desc())
        .limit(1)
    )


def checked_in_booking_for_room(
    db: Session,
    room_id: int,
    *,
    index: RoomAvailabilityIndex | None = None,
) -> HotelBooking | None:
    """الحجز المسكن حالياً على الشقة — حتى لو يوم المغادرة هو اليوم."""
    if index is not None:
        return index.checked_in_by_room.get(int(room_id))
    return db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == room_id,
            HotelBooking.booking_status == BookingStatus.CHECKED_IN,
        )
        .order_by(HotelBooking.id.desc())
        .limit(1)
    )


def open_booking_on_date(
    db: Session,
    room_id: int,
    day: date,
    *,
    index: RoomAvailabilityIndex | None = None,
) -> HotelBooking | None:
    """حجز معلّق/مؤكد/مسكن يغطي هذا اليوم — يشمل المعلّق الذي لا يمنع التوفر العام."""
    checked_in = checked_in_booking_for_room(db, room_id, index=index)
    if checked_in is not None and checked_in.check_in <= day:
        if booking_covers_calendar_day(checked_in.check_in, checked_in.check_out, day):
            return checked_in
        if day <= date.today():
            return checked_in
    if index is not None:
        return index.open_covering_by_room.get(int(room_id))
    return db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == room_id,
            HotelBooking.booking_status.in_(
                [BookingStatus.PENDING, BookingStatus.CONFIRMED]
            ),
            _sql_booking_covers_day(day),
        )
        .order_by(
            (HotelBooking.booking_status == BookingStatus.CONFIRMED).desc(),
            HotelBooking.id.desc(),
        )
        .limit(1)
    )


def next_blocking_booking(
    db: Session,
    room_id: int,
    *,
    after_day: date | None = None,
    index: RoomAvailabilityIndex | None = None,
) -> HotelBooking | None:
    """أقرب حجز مؤكّد بعد يوم معيّن — لا يؤثر على توفر اليوم."""
    after_day = after_day or date.today()
    if index is not None:
        for b in index.future_blocking_by_room.get(int(room_id), ()):
            if b.check_in is not None and b.check_in > after_day:
                return b
        return None
    return db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == room_id,
            HotelBooking.booking_status.in_(BLOCKING_STATUSES),
            HotelBooking.check_in > after_day,
        )
        .order_by(HotelBooking.check_in.asc(), HotelBooking.id.asc())
        .limit(1)
    )


def room_rentability_on_date(
    db: Session,
    room: HotelRoom,
    day: date,
    *,
    index: RoomAvailabilityIndex | None = None,
) -> tuple[bool, str, str, HotelBooking | None, HotelBooking | None]:
    """
    توفر الشقة في يوم محدد.
    يُرجع: (متاحة؟, التسمية, المفتاح, حجز اليوم, أقرب حجز مستقبلي)
    """
    if not room.is_active:
        return False, "معطّلة", "inactive", None, None

    ps = room.physical_status
    if ps in UNAVAILABLE_ROOM_STATUSES:
        label = {
            RoomPhysicalStatus.MAINTENANCE: "غير متاحة — صيانة",
            RoomPhysicalStatus.OUT_OF_SERVICE: "خارج الخدمة",
            RoomPhysicalStatus.BLOCKED: "محجوبة",
        }.get(ps, "غير متاحة")
        key = "maintenance" if ps == RoomPhysicalStatus.MAINTENANCE else "blocked"
        return False, label, key, None, None

    # النزيل المسجّل دخوله يمنع أيام فترة إقامته (والتأخر اليومي) — لا يمنع الحجز بعد المغادرة المجدولة
    booking = blocking_booking_on_date(db, room.id, day, index=index)
    if booking is not None:
        # أقرب حجز بعد انتهاء الإقامة الحالية (أو الحجز المؤكد لليوم)
        after = day
        if getattr(booking, "check_out", None):
            after = booking.check_out - timedelta(days=1)
        upcoming = next_blocking_booking(db, room.id, after_day=after, index=index)
        if upcoming is not None and int(upcoming.id) == int(booking.id):
            upcoming = next_blocking_booking(
                db, room.id, after_day=upcoming.check_in, index=index
            )
        if booking.booking_status == BookingStatus.CHECKED_IN:
            return False, "مشغولة", "occupied", booking, upcoming
        return False, "محجوزة", "reserved", booking, upcoming

    # الحالة الفيزيائية تقيّد «اليوم» فقط؛ الأيام اللاحقة تُحجز مسبقاً إن لم يوجد تعارض تواريخ
    today = date.today()
    if day <= today:
        if ps == RoomPhysicalStatus.OCCUPIED:
            upcoming = next_blocking_booking(db, room.id, after_day=day, index=index)
            return False, "مشغولة", "occupied", None, upcoming
        if ps == RoomPhysicalStatus.DIRTY:
            upcoming = next_blocking_booking(db, room.id, after_day=day, index=index)
            return False, "للتنظيف", "dirty", None, upcoming
        if ps == RoomPhysicalStatus.CLEANING:
            upcoming = next_blocking_booking(db, room.id, after_day=day, index=index)
            return False, "قيد التنظيف", "cleaning", None, upcoming

    upcoming = next_blocking_booking(db, room.id, after_day=day, index=index)
    return True, "متاحة", "available", None, upcoming


def available_rooms_for_type(
    db: Session,
    *,
    room_type_id: int,
    check_in: date,
    check_out: date,
    exclude_booking_id: int | None = None,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
) -> list[HotelRoom]:
    rooms = list(
        db.scalars(
            select(HotelRoom).where(
                HotelRoom.room_type_id == room_type_id,
                HotelRoom.is_active.is_(True),
                # مشغولة/للتنظيف مسموحة للحجز المسبق؛ التعارض يُفحص بالتاريخ
                HotelRoom.physical_status.notin_(UNAVAILABLE_ROOM_STATUSES),
            )
        ).all()
    )
    out: list[HotelRoom] = []
    for room in rooms:
        if not has_room_conflict(
            db,
            room_id=room.id,
            check_in=check_in,
            check_out=check_out,
            exclude_booking_id=exclude_booking_id,
            check_in_time=check_in_time,
            check_out_time=check_out_time,
        ):
            out.append(room)
    return out


def search_availability(
    db: Session,
    *,
    check_in: date,
    check_out: date,
    adults: int = 1,
    children: int = 0,
    property_id: int = 1,
) -> list[AvailabilityResult]:
    if check_out <= check_in:
        return []
    nights = _nights(check_in, check_out)
    types = list(
        db.scalars(
            select(HotelRoomType).where(
                HotelRoomType.property_id == property_id,
                HotelRoomType.is_active.is_(True),
                HotelRoomType.capacity_adults >= adults,
            )
        ).all()
    )
    results: list[AvailabilityResult] = []
    for rt in types:
        avail = available_rooms_for_type(
            db, room_type_id=rt.id, check_in=check_in, check_out=check_out
        )
        if not avail:
            continue
        from modules.hotel.pricing import nightly_rate_for_stay

        nightly = nightly_rate_for_stay(db, room_type_id=rt.id, check_in=check_in, check_out=check_out)
        total = (nightly * nights).quantize(Decimal("0.001"))
        results.append(
            AvailabilityResult(
                room_type_id=rt.id,
                room_type_name=rt.name_ar,
                available_count=len(avail),
                base_price=rt.base_price,
                total_price=total,
            )
        )
    return results


def calendar_bookings(
    db: Session,
    *,
    start: date,
    end: date,
    property_id: int = 1,
) -> list[HotelBooking]:
    return list(
        db.scalars(
            select(HotelBooking)
            .where(
                HotelBooking.property_id == property_id,
                HotelBooking.record_kind == RecordKind.BOOKING,
                HotelBooking.check_in < end,
                HotelBooking.check_out > start,
                HotelBooking.booking_status.notin_(
                    (BookingStatus.CANCELLED, BookingStatus.NO_SHOW, BookingStatus.LATE_CANCELLATION)
                ),
            )
            .order_by(HotelBooking.check_in, HotelBooking.id)
        ).all()
    )

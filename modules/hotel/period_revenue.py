"""استحقاق تأجير الشقق داخل فترة التقرير — ليالي الفترة وإضافاتها فقط."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from modules.hotel.booking_models import HotelBooking, HotelBookingService
from modules.hotel.folio import FolioSummary
from modules.hotel.models import RoomCharge
from modules.hotel.stay_rate_slices import (
    expand_slices_to_night_rates,
    parse_stay_rate_slices,
)

Q = Decimal("0.001")
ZERO = Decimal("0.000")


@dataclass(frozen=True)
class PeriodStayValue:
    nights: int
    accommodation: Decimal
    extras: Decimal
    sales: Decimal
    night_dates: tuple[date, ...]


def local_calendar_date(value: datetime | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        from app.datetime_local import to_local

        local = to_local(value)
        if isinstance(local, datetime):
            return local.date()
        return local if isinstance(local, date) else None
    if isinstance(value, date):
        return value
    return None


def period_calendar_bounds(start: datetime | date, end: datetime | date) -> tuple[date, date]:
    """حدود تقويم المحل. النهاية حصرية. التاريخ الواعي يُحوَّل لتوقيت المحل قبل أخذ اليوم."""
    return _bound_date(start), _bound_date(end)


def _bound_date(value: datetime | date) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            local = local_calendar_date(value)
            if local is not None:
                return local
        return value.date()
    return value


def chargeable_night_dates(booking: HotelBooking) -> list[date]:
    start = booking.first_chargeable_night or booking.check_in
    if booking.check_out <= start:
        if int(booking.nights or 0) > 0:
            return [start]
        return []
    span = (booking.check_out - start).days
    return [start + timedelta(days=i) for i in range(max(span, 0))]


def allocate_accommodation_by_night(
    booking: HotelBooking, net_accommodation: Decimal
) -> list[tuple[date, Decimal]]:
    dates = chargeable_night_dates(booking)
    net = Decimal(str(net_accommodation or 0)).quantize(Q)
    if not dates:
        return []
    weights = _night_weights(booking, len(dates))
    amounts = _split_by_weights(net, weights)
    return list(zip(dates, amounts))


def _night_weights(booking: HotelBooking, night_count: int) -> list[Decimal]:
    parts = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
    if parts:
        rates = expand_slices_to_night_rates(parts, night_count)
        if any(rate > 0 for rate in rates):
            return [Decimal(str(rate)).quantize(Q) for rate in rates]
    return [Decimal("1")] * night_count


def _split_by_weights(amount: Decimal, weights: list[Decimal]) -> list[Decimal]:
    if not weights:
        return []
    total_w = sum(weights, Decimal("0"))
    if total_w <= 0:
        weights = [Decimal("1")] * len(weights)
        total_w = Decimal(len(weights))
    parts: list[Decimal] = []
    running = ZERO
    last = len(weights) - 1
    for i, weight in enumerate(weights):
        if i == last:
            parts.append((amount - running).quantize(Q))
        else:
            share = (amount * weight / total_w).quantize(Q)
            parts.append(share)
            running += share
    return parts


def period_stay_value(
    db: Session,
    booking: HotelBooking,
    folio: FolioSummary,
    start: date,
    end: date,
) -> PeriodStayValue:
    allocated = allocate_accommodation_by_night(booking, folio.accommodation)
    in_period = [(d, amt) for d, amt in allocated if start <= d < end]
    nights = len(in_period)
    accommodation = sum((amt for _, amt in in_period), ZERO).quantize(Q)
    all_dates = [d for d, _ in allocated]
    # المغادرة على حد نهاية الفترة تعني أن صباح المغادرة خارج الفترة، فلا تُسحب إضافاته كلها للشهر السابق
    fully_inside = (
        bool(all_dates)
        and all(start <= d < end for d in all_dates)
        and booking.check_out < end
    )
    extras = _period_extras(db, booking, folio, start, end, fully_inside, allocated)
    sales = (accommodation + extras).quantize(Q)
    return PeriodStayValue(
        nights=nights,
        accommodation=accommodation,
        extras=extras,
        sales=sales,
        night_dates=tuple(d for d, _ in in_period),
    )


def _period_extras(
    db: Session,
    booking: HotelBooking,
    folio: FolioSummary,
    start: date,
    end: date,
    fully_inside: bool,
    allocated: list[tuple[date, Decimal]],
) -> Decimal:
    extras = (Decimal(str(folio.total or 0)) - Decimal(str(folio.accommodation or 0))).quantize(Q)
    if extras <= 0:
        return ZERO
    if fully_inside:
        return extras
    events = _folio_extra_events(db, folio)
    dated = [(amt, day) for amt, day in events if day is not None]
    undated = sum((amt for amt, day in events if day is None), ZERO)
    raw_dated = sum((amt for amt, _day in dated), ZERO)
    if raw_dated <= 0:
        return _prorate_by_nights(extras, allocated, start, end)
    raw_period = sum(
        (amt for amt, day in dated if start <= day < end),
        ZERO,
    )
    dated_share = ZERO
    if raw_period > 0:
        dated_base = extras if undated <= 0 else (extras * raw_dated / (raw_dated + undated)).quantize(Q)
        if raw_period >= raw_dated:
            dated_share = dated_base
        else:
            dated_share = (dated_base * raw_period / raw_dated).quantize(Q)
    undated_share = ZERO
    if undated > 0:
        undated_base = (extras - dated_share).quantize(Q) if raw_period >= raw_dated else (
            extras * undated / (raw_dated + undated)
        ).quantize(Q)
        undated_share = _prorate_by_nights(undated_base, allocated, start, end)
    return (dated_share + undated_share).quantize(Q)


def _prorate_by_nights(
    extras: Decimal,
    allocated: list[tuple[date, Decimal]],
    start: date,
    end: date,
) -> Decimal:
    if not allocated:
        return ZERO
    in_count = sum(1 for day, _amt in allocated if start <= day < end)
    if in_count <= 0:
        return ZERO
    if in_count >= len(allocated):
        return extras
    return (extras * Decimal(in_count) / Decimal(len(allocated))).quantize(Q)


def _folio_extra_events(db: Session, folio: FolioSummary) -> list[tuple[Decimal, date | None]]:
    grouped: dict[tuple[str, int | None, int | None], Decimal] = defaultdict(lambda: ZERO)
    for line in folio.lines or []:
        if line.kind == "accommodation":
            continue
        amount = Decimal(str(line.amount or 0)).quantize(Q)
        if amount == 0:
            continue
        grouped[(line.kind, line.ref_id, line.sale_id)] += amount

    service_ids = {
        ref_id
        for (kind, ref_id, _sale_id), _amt in grouped.items()
        if kind != "pos" and ref_id
    }
    charge_ids = {
        ref_id
        for (kind, ref_id, _sale_id), _amt in grouped.items()
        if kind == "pos" and ref_id
    }
    services = _load_services(db, service_ids)
    charges = _load_charges(db, charge_ids)

    events: list[tuple[Decimal, date | None]] = []
    for (kind, ref_id, sale_id), amount in grouped.items():
        day = None
        if kind == "pos" and ref_id and ref_id in charges:
            day = local_calendar_date(charges[ref_id].created_at)
        elif ref_id and ref_id in services:
            day = local_calendar_date(services[ref_id].created_at)
        elif sale_id:
            day = _sale_day(db, sale_id)
        events.append((amount.quantize(Q), day))
    return events


def _load_services(db: Session, ids: set[int]) -> dict[int, HotelBookingService]:
    if not ids:
        return {}
    from sqlalchemy import select

    rows = db.scalars(
        select(HotelBookingService).where(HotelBookingService.id.in_(ids))
    ).all()
    return {int(row.id): row for row in rows}


def _load_charges(db: Session, ids: set[int]) -> dict[int, RoomCharge]:
    if not ids:
        return {}
    from sqlalchemy import select

    rows = db.scalars(select(RoomCharge).where(RoomCharge.id.in_(ids))).all()
    return {int(row.id): row for row in rows}


def _sale_day(db: Session, sale_id: int) -> date | None:
    from modules.sales.models import Sale

    sale = db.get(Sale, int(sale_id))
    if sale is None:
        return None
    return local_calendar_date(getattr(sale, "created_at", None))


def overlap_room_nights(
    claims: list[tuple[int, int, date]],
) -> tuple[int, int]:
    """claims: (booking_id, room_id, night). يعيد (ليالٍ متداخلة، حجوزات متداخلة)."""
    by_night: dict[tuple[int, date], set[int]] = defaultdict(set)
    for booking_id, room_id, night in claims:
        by_night[(room_id, night)].add(booking_id)
    overlap_nights = 0
    overlap_bookings: set[int] = set()
    for ids in by_night.values():
        if len(ids) < 2:
            continue
        overlap_nights += 1
        overlap_bookings.update(ids)
    return overlap_nights, len(overlap_bookings)

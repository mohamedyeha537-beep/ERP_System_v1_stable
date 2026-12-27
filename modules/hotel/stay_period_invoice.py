"""فاتورة فترة إقامة للطباعة — ليالي من/إلى فقط، بلا يوم بعد نهاية الفترة."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from modules.hotel.folio import FolioLine, FolioSummary
from modules.hotel.period_revenue import (
    allocate_accommodation_by_night,
    chargeable_night_dates,
    local_calendar_date,
)

Q = Decimal("0.001")
ZERO = Decimal("0.000")


def _night_dates(booking) -> list[date]:
    try:
        return list(chargeable_night_dates(booking))
    except Exception:  # noqa: BLE001
        start = getattr(booking, "first_chargeable_night", None) or getattr(
            booking, "check_in", None
        )
        end = getattr(booking, "check_out", None)
        if start is None:
            return []
        if end is None or end <= start:
            return [start]
        return [start + timedelta(days=i) for i in range((end - start).days)]


def clip_stay_nights_to_period(
    booking,
    *,
    date_from: date,
    date_to: date,
) -> tuple[date, date, int] | None:
    """ليالي الفترة: من تاريخ شامل حتى تاريخ النهاية غير شامل، مثل المغادرة."""
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    nights = [d for d in _night_dates(booking) if date_from <= d < date_to]
    if not nights:
        return None
    display_to = date_to
    checkout = getattr(booking, "check_out", None)
    if checkout is not None and checkout < display_to:
        display_to = checkout
    return nights[0], display_to, len(nights)


def _extra_line_day(db: Session | None, line: FolioLine) -> date | None:
    if db is None:
        return None
    kind = str(getattr(line, "kind", "") or "").lower()
    ref_id = getattr(line, "ref_id", None)
    sale_id = getattr(line, "sale_id", None)
    if kind == "pos" and ref_id:
        from modules.hotel.models import RoomCharge

        charge = db.get(RoomCharge, int(ref_id))
        if charge is not None:
            return local_calendar_date(getattr(charge, "created_at", None))
    if ref_id and kind != "pos":
        from modules.hotel.booking_models import HotelBookingService

        svc = db.get(HotelBookingService, int(ref_id))
        if svc is not None:
            return local_calendar_date(getattr(svc, "created_at", None))
    if sale_id:
        from modules.sales.models import Sale

        sale = db.get(Sale, int(sale_id))
        if sale is not None:
            return local_calendar_date(getattr(sale, "created_at", None))
    return None


def apply_period_folio(
    folio: FolioSummary,
    booking,
    *,
    date_from: date,
    date_to: date,
    db: Session | None = None,
) -> FolioSummary:
    """نسخة طباعة للفترة. الفوليو الأصلي لا يتغيّر."""
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    clipped = clip_stay_nights_to_period(booking, date_from=date_from, date_to=date_to)
    allocated = allocate_accommodation_by_night(
        booking, Decimal(str(folio.accommodation or 0)).quantize(Q)
    )
    in_period = [
        (night, amount)
        for night, amount in allocated
        if date_from <= night < date_to
    ]
    accommodation = sum((amount for _night, amount in in_period), ZERO).quantize(Q)

    stay_nights = _night_dates(booking)
    fully_inside = bool(stay_nights) and all(
        date_from <= night < date_to for night in stay_nights
    )
    extra_lines: list[FolioLine] = []
    extras = ZERO
    pos_charges = ZERO
    services = ZERO
    for line in list(folio.lines or []):
        kind = str(getattr(line, "kind", "") or "").lower()
        if kind in ("accommodation", "hotel_cost"):
            continue
        amount = Decimal(str(getattr(line, "amount", 0) or 0)).quantize(Q)
        day = _extra_line_day(db, line)
        keep = False
        if day is not None:
            keep = date_from <= day <= date_to
        elif fully_inside:
            keep = True
        if not keep:
            continue
        extra_lines.append(line)
        extras += amount
        if kind == "pos":
            pos_charges += amount
        else:
            services += amount
    extras = extras.quantize(Q)
    pos_charges = pos_charges.quantize(Q)
    services = services.quantize(Q)

    side = "COMPANY"
    for line in list(folio.lines or []):
        if str(getattr(line, "kind", "") or "").lower() == "accommodation":
            side = str(getattr(line, "folio_side", None) or "COMPANY")
            break
    lines: list[FolioLine] = []
    if accommodation > 0 and clipped is not None:
        start, end, count = clipped
        lines.append(
            FolioLine(
                kind="accommodation",
                description=(
                    f"إقامة الفترة {start.isoformat()} → {end.isoformat()} — {count} ليلة"
                ),
                amount=accommodation,
                folio_side=side if side in ("COMPANY", "GUEST", "SHARED") else "COMPANY",
            )
        )
    lines.extend(extra_lines)

    total = (accommodation + extras).quantize(Q)
    paid = Decimal(str(folio.paid or 0)).quantize(Q)
    balance = (total - paid).quantize(Q)
    company_total = ZERO
    guest_total = ZERO
    for line in lines:
        amt = Decimal(str(line.amount or 0)).quantize(Q)
        line_side = str(getattr(line, "folio_side", "") or "").upper()
        if line_side == "COMPANY":
            company_total += amt
        elif line_side == "GUEST":
            guest_total += amt
        elif line_side == "SHARED":
            half = (amt / 2).quantize(Q)
            company_total += half
            guest_total += (amt - half).quantize(Q)
        else:
            guest_total += amt
    return replace(
        folio,
        accommodation=accommodation,
        pos_charges=pos_charges,
        services=services,
        discount=ZERO,
        paid=paid,
        total=total,
        balance=balance,
        lines=lines,
        company_folio=None,
        guest_folio=None,
        company_total=company_total.quantize(Q),
        guest_total=guest_total.quantize(Q),
    )

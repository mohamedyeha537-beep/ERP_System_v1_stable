"""فاتورة ليلة واحدة للطباعة — لا تغيّر الفوليو ولا المدفوع ولا الفاتورة النهائية."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from modules.hotel.folio import FolioLine, FolioSummary
from modules.hotel.stay_rate_slices import expand_slices_to_night_rates, parse_stay_rate_slices

Q = Decimal("0.001")


def parse_stay_night(raw: str | None) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def stay_night_bounds(booking) -> tuple[date, date] | None:
    start = _as_date(getattr(booking, "first_chargeable_night", None)) or _as_date(
        getattr(booking, "check_in", None)
    )
    end = _as_date(getattr(booking, "check_out", None))
    if start is None or end is None or end <= start:
        return None
    return start, end


def _night_rates(booking) -> list[Decimal]:
    bounds = stay_night_bounds(booking)
    if bounds is None:
        return []
    start, end = bounds
    nights = (end - start).days
    parts = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
    if parts:
        return expand_slices_to_night_rates(parts, nights)
    rate = Decimal(str(getattr(booking, "nightly_rate", 0) or 0)).quantize(Q)
    return [rate] * nights


def night_rate_on(booking, night: date) -> Decimal | None:
    bounds = stay_night_bounds(booking)
    if bounds is None:
        return None
    start, end = bounds
    if night < start or night >= end:
        return None
    rates = _night_rates(booking)
    idx = (night - start).days
    if idx < 0 or idx >= len(rates):
        return None
    return Decimal(str(rates[idx])).quantize(Q)


def _night_net_amount(booking, night: date) -> Decimal:
    rate = night_rate_on(booking, night)
    if rate is None:
        raise ValueError("هذه الليلة خارج مدة الإقامة المفوترة.")
    rates = _night_rates(booking)
    gross = sum(rates, Decimal("0")).quantize(Q)
    discount = Decimal(str(getattr(booking, "discount_amount", 0) or 0)).quantize(Q)
    if gross <= 0 or discount <= 0:
        return rate
    share = (discount * rate / gross).quantize(Q)
    net = (rate - share).quantize(Q)
    return net if net > 0 else Decimal("0").quantize(Q)


def _paid_toward_night(booking, folio: FolioSummary, night: date, night_amount: Decimal) -> Decimal:
    bounds = stay_night_bounds(booking)
    if bounds is None:
        return Decimal("0").quantize(Q)
    start, _end = bounds
    prior = Decimal("0")
    cursor = start
    while cursor < night:
        prior += _night_net_amount(booking, cursor)
        cursor += timedelta(days=1)
    paid = Decimal(str(getattr(folio, "paid", 0) or 0)).quantize(Q)
    leftover = (paid - prior).quantize(Q)
    if leftover <= 0:
        return Decimal("0").quantize(Q)
    return min(night_amount, leftover).quantize(Q)


def apply_night_only_folio(folio: FolioSummary, booking, night: date) -> FolioSummary:
    """يعيد نسخة طباعة لليلة واحدة. كائن الفوليو الأصلي يبقى كما هو."""
    amount = _night_net_amount(booking, night)
    side = "COMPANY"
    for line in list(folio.lines or []):
        if str(getattr(line, "kind", "") or "").lower() == "accommodation":
            side = str(getattr(line, "folio_side", None) or "COMPANY")
            break
    paid = _paid_toward_night(booking, folio, night, amount)
    line = FolioLine(
        kind="accommodation",
        description=f"إقامة ليلة واحدة — {night.isoformat()}",
        amount=amount,
        folio_side=side if side in ("COMPANY", "GUEST", "SHARED") else "COMPANY",
    )
    balance = (amount - paid).quantize(Q)
    company_total = amount if line.folio_side == "COMPANY" else Decimal("0").quantize(Q)
    guest_total = amount if line.folio_side == "GUEST" else Decimal("0").quantize(Q)
    if line.folio_side == "SHARED":
        half = (amount / 2).quantize(Q)
        company_total = half
        guest_total = (amount - half).quantize(Q)
    return replace(
        folio,
        accommodation=amount,
        pos_charges=Decimal("0").quantize(Q),
        services=Decimal("0").quantize(Q),
        discount=Decimal("0").quantize(Q),
        paid=paid,
        total=amount,
        balance=balance,
        lines=[line],
        company_folio=None,
        guest_folio=None,
        company_total=company_total,
        guest_total=guest_total,
    )


def night_invoice_banner(night: date) -> str:
    checkout = night + timedelta(days=1)
    return (
        f"فاتورة يوم واحد فقط — ليلة {night.isoformat()} "
        f"حتى مغادرة {checkout.isoformat()} — بدون باقي الليالي وبدون مطعم أو خدمات"
    )

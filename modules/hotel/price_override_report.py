"""تقرير حجوزات بتجاوز/خصم سعر أدمن."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import HotelBooking


@dataclass(frozen=True)
class PriceOverrideRow:
    booking_id: int
    guest_name: str
    check_in: date | None
    check_out: date | None
    nightly_rate: Decimal
    discount_amount: Decimal
    override_note: str
    created_at: datetime | None
    status: str


def _extract_override_note(notes: str | None) -> str:
    text = notes or ""
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("خصم أدمن:"):
            return s
    return ""


def list_price_override_bookings(
    db: Session,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 200,
) -> list[PriceOverrideRow]:
    """حجوزات فيها خصم أدمن مسجّل في الملاحظات."""
    stmt = (
        select(HotelBooking)
        .where(
            or_(
                HotelBooking.notes.ilike("%خصم أدمن:%"),
                HotelBooking.internal_notes.ilike("%خصم أدمن:%"),
            )
        )
        .order_by(HotelBooking.id.desc())
        .limit(limit)
    )
    if date_from is not None:
        start = datetime.combine(date_from, time.min).replace(tzinfo=timezone.utc)
        stmt = stmt.where(HotelBooking.created_at >= start)
    if date_to is not None:
        end = datetime.combine(date_to, time.max).replace(tzinfo=timezone.utc)
        stmt = stmt.where(HotelBooking.created_at <= end)

    rows: list[PriceOverrideRow] = []
    for b in db.scalars(stmt).all():
        note = _extract_override_note(b.notes) or _extract_override_note(
            b.internal_notes
        )
        st = (
            b.booking_status.value
            if hasattr(b.booking_status, "value")
            else str(b.booking_status or "")
        )
        rows.append(
            PriceOverrideRow(
                booking_id=int(b.id),
                guest_name=(b.guest_name or "").strip() or f"#{b.id}",
                check_in=b.check_in,
                check_out=b.check_out,
                nightly_rate=Decimal(str(b.nightly_rate or 0)),
                discount_amount=Decimal(str(b.discount_amount or 0)),
                override_note=note,
                created_at=b.created_at,
                status=st,
            )
        )
    return rows

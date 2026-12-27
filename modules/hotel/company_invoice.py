"""فاتورة نهائية مجمّعة — للأفراد والشركات حسب الاسم/الحساب."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from modules.customers.models import Customer
from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind
from modules.hotel.booking_service import invoice_occupant_label
from modules.hotel.folio import FolioLine, FolioSummary, build_folio, clear_folio_cache
from modules.hotel.models import HotelRoom

Q = Decimal("0.001")

_PARTY_FILTER_MODES = frozenset({"booking", "date", "day", "night"})


@dataclass(frozen=True)
class PartyInvoiceFilterResolved:
    """نتيجة توحيد وضع التصفية قبل جلب الحجوزات."""

    filter_mode: str
    date_from: date | None
    date_to: date | None
    booking_ids: list[int] | None
    stay_night: date | None


def resolve_party_invoice_filters(
    filter_mode: str | None,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    booking_ids: list[int] | None = None,
    stay_night: date | None = None,
) -> PartyInvoiceFilterResolved:
    """يوحّد أوضاع الفاتورة المجمّعة: حجز / يوم / فترة / ليلة واحدة.

    في أوضاع التاريخ واليوم والليلة تبقى قائمة الحجوزات المحدّدة فعّالة
    (تقاطع) إن وُجدت — لا تُلغى الفترة بعضها البعض.
    """
    mode = (filter_mode or "booking").strip().lower()
    if mode not in _PARTY_FILTER_MODES:
        mode = "booking"

    ids: list[int] | None = None
    if booking_ids:
        cleaned = sorted({int(x) for x in booking_ids if int(x) > 0})
        ids = cleaned or None

    night = stay_night
    use_from = date_from
    use_to = date_to

    if mode == "booking":
        return PartyInvoiceFilterResolved(
            filter_mode="booking",
            date_from=None,
            date_to=None,
            booking_ids=ids,
            stay_night=night,
        )

    if mode == "night":
        if night is None and use_from is not None and (
            use_to is None or use_to == use_from
        ):
            night = use_from
        if night is not None:
            use_from = night
            use_to = night
        return PartyInvoiceFilterResolved(
            filter_mode="night",
            date_from=use_from,
            date_to=use_to,
            booking_ids=ids,
            stay_night=night,
        )

    if mode == "day":
        day = use_from or use_to or night
        if day is not None:
            use_from = day
            use_to = day
        return PartyInvoiceFilterResolved(
            filter_mode="day",
            date_from=use_from,
            date_to=use_to,
            booking_ids=ids,
            stay_night=night,
        )

    # mode == "date"
    return PartyInvoiceFilterResolved(
        filter_mode="date",
        date_from=use_from,
        date_to=use_to,
        booking_ids=ids,
        stay_night=night,
    )


@dataclass
class PartyInvoiceBookingBlock:
    booking_id: int
    reference: str
    guest_name: str
    room_number: str | None
    check_in: date | None
    check_out: date | None
    status: str
    lines: list[FolioLine]
    accommodation: Decimal
    services: Decimal
    pos_charges: Decimal
    discount: Decimal
    total: Decimal
    paid: Decimal
    balance: Decimal
    per_booking_invoice_url: str


@dataclass
class PartyConsolidatedInvoice:
    party_id: int
    party_name: str
    party_phone: str | None
    party_kind: str  # COMPANY | INDIVIDUAL
    date_from: date | None
    date_to: date | None
    filter_mode: str  # booking | date | day | night
    charges_scope: str = "all"  # all | accommodation | extras | pos_laundry | pos | laundry
    stay_night: date | None = None
    blocks: list[PartyInvoiceBookingBlock] = field(default_factory=list)
    grand_total: Decimal = Decimal("0")
    grand_paid: Decimal = Decimal("0")
    grand_balance: Decimal = Decimal("0")
    booking_count: int = 0

    # توافق مع القالب القديم
    @property
    def company_id(self) -> int:
        return self.party_id

    @property
    def company_name(self) -> str:
        return self.party_name

    @property
    def company_phone(self) -> str | None:
        return self.party_phone


# أسماء قديمة للتوافق
CompanyInvoiceBookingBlock = PartyInvoiceBookingBlock
CompanyConsolidatedInvoice = PartyConsolidatedInvoice


def list_party_bookings_for_invoice(
    db: Session,
    customer: Customer | int,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    booking_ids: list[int] | None = None,
    include_cancelled: bool = False,
    limit: int = 200,
) -> list[HotelBooking]:
    """حجوزات الفرد أو الشركة — بالربط أو الهاتف — مع فترة أو قائمة حجوزات."""
    from modules.customers.account_balance import _customer_booking_match_clauses

    if isinstance(customer, int):
        cust = db.get(Customer, int(customer))
        if cust is None:
            return []
        customer = cust

    clauses = _customer_booking_match_clauses(customer)
    if not clauses:
        return []

    stmt = (
        select(HotelBooking)
        .where(
            or_(*clauses),
            HotelBooking.record_kind == RecordKind.BOOKING,
        )
        .options(
            joinedload(HotelBooking.room),
            joinedload(HotelBooking.guests),
        )
        .order_by(HotelBooking.check_in.desc(), HotelBooking.id.desc())
        .limit(limit)
    )
    if booking_ids:
        ids = [int(x) for x in booking_ids if int(x) > 0]
        if not ids:
            return []
        stmt = stmt.where(HotelBooking.id.in_(ids))
    if not include_cancelled:
        stmt = stmt.where(
            HotelBooking.booking_status.notin_(
                (
                    BookingStatus.CANCELLED,
                    BookingStatus.NO_SHOW,
                    BookingStatus.LATE_CANCELLATION,
                )
            )
        )
    if date_from is not None:
        stmt = stmt.where(
            or_(
                HotelBooking.check_out >= date_from,
                HotelBooking.check_in >= date_from,
            )
        )
    if date_to is not None:
        stmt = stmt.where(HotelBooking.check_in <= date_to)

    rows = list(db.scalars(stmt).unique().all())
    if date_from is None and date_to is None:
        return rows
    out: list[HotelBooking] = []
    for b in rows:
        ci = b.check_in
        co = b.check_out or b.check_in
        if date_from and co < date_from:
            continue
        if date_to and ci > date_to:
            continue
        out.append(b)
    return out


def list_company_bookings_for_invoice(
    db: Session,
    company_id: int,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    booking_ids: list[int] | None = None,
    include_cancelled: bool = False,
    limit: int = 200,
) -> list[HotelBooking]:
    return list_party_bookings_for_invoice(
        db,
        company_id,
        date_from=date_from,
        date_to=date_to,
        booking_ids=booking_ids,
        include_cancelled=include_cancelled,
        limit=limit,
    )


_STATUS_AR = {
    "PENDING": "قيد الانتظار",
    "CONFIRMED": "مؤكد",
    "CHECKED_IN": "مسكون",
    "CHECKED_OUT": "مغادر",
    "CANCELLED": "ملغى",
    "NO_SHOW": "لم يحضر",
    "LATE_CANCELLATION": "إلغاء متأخر",
}


def party_bookings_ui_rows(
    db: Session,
    customer: Customer | int,
    *,
    limit: int = 100,
) -> list[dict]:
    """صفوف جاهزة للقالب: قائمة اختيار الحجوزات للفاتورة المجمّعة."""
    bookings = list_party_bookings_for_invoice(db, customer, limit=limit)
    rows: list[dict] = []
    for b in bookings:
        db.expire(b, ["guests"])
        st = getattr(b.booking_status, "value", str(b.booking_status or ""))
        st = str(st or "").upper()
        room_no = None
        try:
            if getattr(b, "room", None) is not None:
                room_no = str(b.room.number)
            elif b.room_id:
                room = db.get(HotelRoom, int(b.room_id))
                if room is not None:
                    room_no = str(room.number)
        except Exception:  # noqa: BLE001
            room_no = str(b.room_id) if b.room_id else None
        rows.append(
            {
                "id": int(b.id),
                "reference": str(b.reference or b.id),
                "guest_name": invoice_occupant_label(b),
                "room_number": room_no,
                "check_in": b.check_in,
                "check_out": b.check_out,
                "status": st,
                "status_ar": _STATUS_AR.get(st, st or "—"),
            }
        )
    return rows


# خيارات نطاق بنود الفاتورة (مجمّعة أو منفردة)
CHARGES_SCOPE_ALL = "all"
CHARGES_SCOPE_ACCOMMODATION = "accommodation"
CHARGES_SCOPE_EXTRAS = "extras"
CHARGES_SCOPE_POS_LAUNDRY = "pos_laundry"
CHARGES_SCOPE_POS = "pos"
CHARGES_SCOPE_LAUNDRY = "laundry"

CHARGES_SCOPE_LABELS_AR: dict[str, str] = {
    CHARGES_SCOPE_ALL: "الكل — إقامة + مطعم + مغسلة + خدمات",
    CHARGES_SCOPE_ACCOMMODATION: "إقامة فقط (بدون مطعم/مغسلة/خدمات)",
    CHARGES_SCOPE_EXTRAS: "مطعم + مغسلة + خدمات (بدون إقامة)",
    CHARGES_SCOPE_POS_LAUNDRY: "مطعم + مغسلة فقط",
    CHARGES_SCOPE_POS: "فواتير المطعم فقط",
    CHARGES_SCOPE_LAUNDRY: "فواتير المغسلة فقط",
}

_SCOPE_KIND_SETS: dict[str, frozenset[str]] = {
    CHARGES_SCOPE_ACCOMMODATION: frozenset({"accommodation"}),
    CHARGES_SCOPE_EXTRAS: frozenset({"pos", "laundry", "service", "violation"}),
    CHARGES_SCOPE_POS_LAUNDRY: frozenset({"pos", "laundry"}),
    CHARGES_SCOPE_POS: frozenset({"pos"}),
    CHARGES_SCOPE_LAUNDRY: frozenset({"laundry"}),
}


def normalize_charges_scope(raw: str | None) -> str:
    text = (raw or "all").strip().lower().replace("-", "_")
    if text in (
        "accommodation",
        "stay",
        "stay_only",
        "accommodation_only",
    ):
        return CHARGES_SCOPE_ACCOMMODATION
    if text in (
        "extras",
        "services",
        "non_stay",
        "restaurant_laundry_services",
        "without_accommodation",
    ):
        return CHARGES_SCOPE_EXTRAS
    if text in (
        "pos_laundry",
        "restaurant_laundry",
        "meals_laundry",
        "fnb_laundry",
    ):
        return CHARGES_SCOPE_POS_LAUNDRY
    if text in ("pos", "restaurant", "meals", "fnb"):
        return CHARGES_SCOPE_POS
    if text in ("laundry", "wash"):
        return CHARGES_SCOPE_LAUNDRY
    return CHARGES_SCOPE_ALL


def charges_scope_label(scope: str | None) -> str:
    key = normalize_charges_scope(scope)
    return CHARGES_SCOPE_LABELS_AR.get(key, CHARGES_SCOPE_LABELS_AR[CHARGES_SCOPE_ALL])


def line_kind_matches_scope(kind: str | None, *, charges_scope: str) -> bool:
    scope = normalize_charges_scope(charges_scope)
    if scope == CHARGES_SCOPE_ALL:
        return str(kind or "").lower() != "hotel_cost"
    want = _SCOPE_KIND_SETS.get(scope)
    if not want:
        return True
    return str(kind or "").lower() in want


def filter_folio_lines_by_scope(
    lines: list[FolioLine] | None, *, charges_scope: str
) -> list[FolioLine]:
    scope = normalize_charges_scope(charges_scope)
    out: list[FolioLine] = []
    for ln in list(lines or []):
        kind = str(getattr(ln, "kind", "") or "").lower()
        if kind == "hotel_cost":
            continue
        if line_kind_matches_scope(kind, charges_scope=scope):
            out.append(ln)
    return out


def _block_from_folio_scope(
    folio: FolioSummary,
    *,
    charges_scope: str,
) -> tuple[list[FolioLine], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    """يرجع (lines, accommodation, services, pos, discount, total, paid, balance)."""
    zero = Decimal("0").quantize(Q)
    accommodation = Decimal(str(folio.accommodation or 0)).quantize(Q)
    services = Decimal(str(folio.services or 0)).quantize(Q)
    pos_charges = Decimal(str(folio.pos_charges or 0)).quantize(Q)
    discount = Decimal(str(folio.discount or 0)).quantize(Q)
    paid_all = Decimal(str(folio.paid or 0)).quantize(Q)
    scope = normalize_charges_scope(charges_scope)

    if scope == CHARGES_SCOPE_ALL:
        lines = [
            ln
            for ln in list(folio.lines or [])
            if str(getattr(ln, "kind", "") or "").lower() != "hotel_cost"
        ]
        total = Decimal(str(folio.total or 0)).quantize(Q)
        paid = paid_all
        balance = Decimal(str(folio.balance or 0)).quantize(Q)
        return lines, accommodation, services, pos_charges, discount, total, paid, balance

    lines = filter_folio_lines_by_scope(list(folio.lines or []), charges_scope=scope)
    # إجمالي البنود المختارة من المبالغ الفعلية
    total = sum(
        (Decimal(str(getattr(ln, "amount", 0) or 0)) for ln in lines),
        zero,
    ).quantize(Q)

    if scope == CHARGES_SCOPE_ACCOMMODATION:
        acc_out = accommodation
        svc_out = zero
        pos_out = zero
        # المدفوع يُخصَّص أولاً للإقامة
        paid = min(paid_all, total).quantize(Q)
    else:
        acc_out = zero
        pos_out = sum(
            (
                Decimal(str(getattr(ln, "amount", 0) or 0))
                for ln in lines
                if str(getattr(ln, "kind", "") or "").lower() == "pos"
            ),
            zero,
        ).quantize(Q)
        svc_out = sum(
            (
                Decimal(str(getattr(ln, "amount", 0) or 0))
                for ln in lines
                if str(getattr(ln, "kind", "") or "").lower() != "pos"
            ),
            zero,
        ).quantize(Q)
        # بعد تغطية الإقامة يُحسب المتبقي من المدفوع على البنود المختارة
        paid_after_stay = max(zero, paid_all - accommodation)
        paid = min(paid_after_stay, total).quantize(Q)

    balance = max(zero, total - paid)
    disc_out = discount if scope == CHARGES_SCOPE_ACCOMMODATION else zero
    return lines, acc_out, svc_out, pos_out, disc_out, total, paid, balance


def build_party_consolidated_invoice(
    db: Session,
    customer: Customer | int,
    *,
    party_name: str | None = None,
    party_phone: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    booking_ids: list[int] | None = None,
    include_cancelled: bool = False,
    filter_mode: str = "booking",
    charges_scope: str = "all",
    stay_night: date | None = None,
) -> PartyConsolidatedInvoice:
    """يبني فاتورة نهائية: لكل حجز بنود حسب charges_scope.

    النطاقات: all | accommodation | extras | pos_laundry | pos | laundry
    """
    if isinstance(customer, int):
        cust = db.get(Customer, int(customer))
        if cust is None:
            raise ValueError("العميل غير موجود")
        customer = cust

    kind = getattr(customer.customer_type, "value", str(customer.customer_type or ""))
    kind = (kind or "INDIVIDUAL").upper()
    name = (party_name or "").strip()
    if not name:
        name = (
            (customer.company_name or customer.name or "").strip()
            or f"{'شركة' if kind == 'COMPANY' else 'عميل'} #{customer.id}"
        )
    phone = (party_phone if party_phone is not None else customer.phone) or None
    phone = (str(phone).strip() or None) if phone else None

    resolved = resolve_party_invoice_filters(
        filter_mode,
        date_from=date_from,
        date_to=date_to,
        booking_ids=booking_ids,
        stay_night=stay_night,
    )
    mode = resolved.filter_mode
    use_ids = resolved.booking_ids
    use_from = resolved.date_from
    use_to = resolved.date_to
    stay_night = resolved.stay_night
    scope = normalize_charges_scope(charges_scope)
    if stay_night is not None:
        scope = "accommodation"

    bookings = list_party_bookings_for_invoice(
        db,
        customer,
        date_from=use_from,
        date_to=use_to,
        booking_ids=use_ids,
        include_cancelled=include_cancelled,
    )
    inv = PartyConsolidatedInvoice(
        party_id=int(customer.id),
        party_name=name,
        party_phone=phone,
        party_kind=kind,
        date_from=use_from,
        date_to=use_to,
        filter_mode=mode,
        charges_scope=scope,
        stay_night=stay_night,
    )
    clear_folio_cache(db)
    for booking in bookings:
        db.expire(booking, ["guests"])
        try:
            folio: FolioSummary = build_folio(
                db, int(booking.id), pos_item_details=False
            )
        except Exception:  # noqa: BLE001
            continue
        block_check_in = booking.check_in
        block_check_out = booking.check_out
        if (
            stay_night is None
            and mode == "date"
            and use_from is not None
            and use_to is not None
        ):
            from modules.hotel.stay_period_invoice import (
                apply_period_folio,
                clip_stay_nights_to_period,
            )

            clipped = clip_stay_nights_to_period(
                booking, date_from=use_from, date_to=use_to
            )
            folio = apply_period_folio(
                folio,
                booking,
                date_from=use_from,
                date_to=use_to,
                db=db,
            )
            if clipped is None:
                continue
            block_check_in, block_check_out = clipped[0], clipped[1]
        if stay_night is not None:
            from datetime import timedelta

            from modules.hotel.stay_night_invoice import apply_night_only_folio

            try:
                folio = apply_night_only_folio(folio, booking, stay_night)
            except ValueError:
                continue
            block_check_in = stay_night
            block_check_out = stay_night + timedelta(days=1)
        (
            lines,
            accommodation,
            services,
            pos_charges,
            discount,
            total,
            paid,
            balance,
        ) = _block_from_folio_scope(folio, charges_scope=scope)
        if scope == "accommodation" and accommodation <= 0 and total <= 0:
            continue
        room_no = None
        if booking.room_id:
            room = booking.room or db.get(HotelRoom, int(booking.room_id))
            if room is not None:
                room_no = str(room.number)
        st = getattr(booking.booking_status, "value", str(booking.booking_status))
        block = PartyInvoiceBookingBlock(
            booking_id=int(booking.id),
            reference=str(booking.reference or booking.id),
            guest_name=invoice_occupant_label(booking),
            room_number=room_no,
            check_in=block_check_in,
            check_out=block_check_out,
            status=str(st),
            lines=lines,
            accommodation=accommodation,
            services=services,
            pos_charges=pos_charges,
            discount=discount,
            total=total,
            paid=paid,
            balance=balance,
            per_booking_invoice_url=(
                f"/admin/hotel/bookings/{int(booking.id)}/receipt?doc=invoice"
                + (f"&night={stay_night.isoformat()}" if stay_night is not None else "")
            ),
        )
        inv.blocks.append(block)
        inv.grand_total += block.total
        inv.grand_paid += block.paid
        inv.grand_balance += block.balance

    inv.grand_total = inv.grand_total.quantize(Q)
    inv.grand_paid = inv.grand_paid.quantize(Q)
    inv.grand_balance = inv.grand_balance.quantize(Q)
    inv.booking_count = len(inv.blocks)
    return inv


def build_company_consolidated_invoice(
    db: Session,
    company_id: int,
    *,
    company_name: str,
    company_phone: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    booking_ids: list[int] | None = None,
    include_cancelled: bool = False,
    filter_mode: str | None = None,
    charges_scope: str = "all",
    stay_night: date | None = None,
) -> PartyConsolidatedInvoice:
    mode = filter_mode
    if mode is None:
        if stay_night is not None:
            mode = "night"
        elif (date_from or date_to) and date_from == date_to and date_from is not None:
            mode = "day"
        elif date_from or date_to:
            mode = "date"
        else:
            mode = "booking"
    return build_party_consolidated_invoice(
        db,
        company_id,
        party_name=company_name,
        party_phone=company_phone,
        date_from=date_from,
        date_to=date_to,
        booking_ids=booking_ids,
        include_cancelled=include_cancelled,
        filter_mode=mode,
        charges_scope=charges_scope,
        stay_night=stay_night,
    )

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
    filter_mode: str  # date | booking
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
) -> PartyConsolidatedInvoice:
    """يبني فاتورة نهائية: لكل حجز بنود الإقامة + الخدمات + المطعم على الشقة."""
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

    mode = (filter_mode or "booking").strip().lower()
    if mode not in ("date", "booking"):
        mode = "booking"

    # حسب التاريخ: لا نقيّد بقائمة الحجوزات
    # حسب الحجز: نستخدم booking_ids ونتجاهل الفترة إن وُجدت قائمة
    use_ids = booking_ids if mode == "booking" else None
    use_from = date_from if mode == "date" else None
    use_to = date_to if mode == "date" else None
    if mode == "booking" and not use_ids:
        # بلا تحديد = كل الحجوزات (مثل الكل)
        use_ids = None
        use_from = None
        use_to = None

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
            check_in=booking.check_in,
            check_out=booking.check_out,
            status=str(st),
            lines=list(folio.lines or []),
            accommodation=Decimal(str(folio.accommodation or 0)).quantize(Q),
            services=Decimal(str(folio.services or 0)).quantize(Q),
            pos_charges=Decimal(str(folio.pos_charges or 0)).quantize(Q),
            discount=Decimal(str(folio.discount or 0)).quantize(Q),
            total=Decimal(str(folio.total or 0)).quantize(Q),
            paid=Decimal(str(folio.paid or 0)).quantize(Q),
            balance=Decimal(str(folio.balance or 0)).quantize(Q),
            per_booking_invoice_url=(
                f"/admin/hotel/bookings/{int(booking.id)}/receipt?doc=invoice"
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
) -> PartyConsolidatedInvoice:
    mode = filter_mode
    if mode is None:
        mode = "date" if (date_from or date_to) and not booking_ids else "booking"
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
    )

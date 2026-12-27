"""تسوية فوليو شقق نفس النزيل: رصيد شقة يغطي مستحق شقة أخرى بلا قبض جديد."""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hotel.audit import log_audit
from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind

_OPEN = (
    BookingStatus.PENDING,
    BookingStatus.CONFIRMED,
    BookingStatus.CHECKED_IN,
)
_Q = Decimal("0.001")
_ZERO = Decimal("0")
_DUMMY_PHONES = {"123456789", "00000000", "00"}


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(_Q)


def _digits_phone(raw: str | None) -> str:
    digits = re.sub(r"\D+", "", raw or "")
    if digits.startswith("218") and len(digits) > 9:
        digits = digits[3:]
    if digits.startswith("0") and len(digits) > 9:
        digits = digits.lstrip("0")
    return digits


def _usable_phone(raw: str | None) -> str:
    digits = _digits_phone(raw)
    if len(digits) < 8 or digits in _DUMMY_PHONES or len(set(digits)) == 1:
        return ""
    return digits


def _status(booking: HotelBooking) -> BookingStatus | None:
    st = booking.booking_status
    if isinstance(st, BookingStatus):
        return st
    try:
        return BookingStatus(str(st))
    except Exception:  # noqa: BLE001
        return None


def _is_open_booking(booking: HotelBooking | None) -> bool:
    if booking is None:
        return False
    if getattr(booking, "record_kind", None) == RecordKind.QUOTATION:
        return False
    return _status(booking) in _OPEN


def _overlaps(a: HotelBooking, b: HotelBooking) -> bool:
    if not a.check_in or not a.check_out or not b.check_in or not b.check_out:
        return False
    return a.check_in <= b.check_out and b.check_in <= a.check_out


def _same_party(a: HotelBooking, b: HotelBooking) -> bool:
    if int(a.id) == int(b.id):
        return True
    a_cust = int(getattr(a, "customer_id", None) or 0)
    b_cust = int(getattr(b, "customer_id", None) or 0)
    if a_cust and b_cust and a_cust == b_cust:
        return True
    a_co = int(getattr(a, "company_customer_id", None) or 0)
    b_co = int(getattr(b, "company_customer_id", None) or 0)
    if a_co and b_co and a_co == b_co:
        return True
    a_phone = _usable_phone(a.guest_phone or a.company_contact_phone)
    b_phone = _usable_phone(b.guest_phone or b.company_contact_phone)
    return bool(a_phone and b_phone and a_phone == b_phone)


def list_overlapping_party_bookings(db: Session, booking: HotelBooking) -> list[HotelBooking]:
    """حجوزات مفتوحة لنفس الطرف وتتداخل تواريخ إقامتها مع هذا الحجز."""
    if not _is_open_booking(booking):
        return []
    rows = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.record_kind == RecordKind.BOOKING,
                HotelBooking.booking_status.in_(_OPEN),
            )
        ).all()
    )
    out: list[HotelBooking] = []
    for row in rows:
        if not _same_party(booking, row):
            continue
        if not _overlaps(booking, row):
            continue
        out.append(row)
    out.sort(key=lambda b: int(b.id))
    return out


def _folio_balance(db: Session, booking_id: int) -> Decimal:
    from modules.hotel.folio import build_folio, clear_folio_cache

    try:
        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    return _money(build_folio(db, int(booking_id)).balance)


def rebalance_party_open_folios(
    db: Session,
    booking: HotelBooking,
    *,
    user_id: int | None = None,
) -> Decimal:
    """إن كان لنفس النزيل شقة برصيد وأخرى بمستحق، يُنقل الرصيد عبر المحفظة ثم يُغطّى المستحق.

    لا يُنشئ إيصال قبض جديداً ولا يزيد نقد الجلسة. الشقة الواحدة بلا شقيقة مدينة تبقى كما هي
    ليُصرف رصيدها لاحقاً إن لزم.
    """
    if not _is_open_booking(booking):
        return _ZERO
    group = list_overlapping_party_bookings(db, booking)
    if len(group) < 2:
        return _ZERO

    credits: list[HotelBooking] = []
    debts: list[HotelBooking] = []
    for row in group:
        bal = _folio_balance(db, int(row.id))
        if bal < -_Q:
            credits.append(row)
        elif bal > _Q:
            debts.append(row)
    if not credits or not debts:
        return _ZERO

    from modules.hotel.booking_service import (
        auto_cover_booking_wallets,
        transfer_booking_overpay_to_customer_wallet,
    )
    from modules.hotel.folio import clear_folio_cache

    moved = _ZERO
    for row in credits:
        amt = transfer_booking_overpay_to_customer_wallet(
            db,
            row,
            user_id=user_id,
            note=f"تسوية شقق لنفس النزيل — رصيد حجز {row.reference}",
        )
        moved += _money(amt)

    if moved <= _Q:
        return _ZERO

    for row in group:
        try:
            auto_cover_booking_wallets(db, row, user_id=user_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            from modules.hotel.booking_debts import sync_open_debts_with_folio

            sync_open_debts_with_folio(db, int(row.id), user_id=user_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            from modules.hotel.folio import booking_balance_due
            from modules.hotel.follow_up import (
                clear_claim_wa_if_settled,
                mark_stay_debt_watch,
            )

            clear_claim_wa_if_settled(db, row)
            if booking_balance_due(db, int(row.id)) <= _Q:
                mark_stay_debt_watch(
                    db, int(row.id), user_id=user_id, clear=True
                )
        except Exception:  # noqa: BLE001
            pass

    try:
        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    log_audit(
        db,
        entity_type="booking",
        entity_id=int(booking.id),
        action="sibling_folio_rebalance",
        new_value=str(moved.quantize(_Q)),
        reason="تسوية رصيد شقة مع مستحق شقة أخرى لنفس النزيل عبر المحفظة",
        user_id=user_id,
    )
    db.flush()
    return moved.quantize(_Q)


def rebalance_open_party_folios_for_booking_id(
    db: Session,
    booking_id: int,
    *,
    user_id: int | None = None,
) -> Decimal:
    booking = db.get(HotelBooking, int(booking_id))
    if booking is None:
        return _ZERO
    return rebalance_party_open_folios(db, booking, user_id=user_id)

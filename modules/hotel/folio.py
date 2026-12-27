"""كشف حساب الشقة (Folio) — إقامة + POS + خدمات."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, noload, selectinload

from modules.hotel.booking_models import BookingStatus, HotelBooking, HotelBookingService
from modules.hotel.models import RoomCharge
from modules.refunds.service import sale_outstanding_total, sale_outstanding_totals
from modules.sales.models import Sale, SaleContext, SaleStatus

LAUNDRY_KEYWORDS = ("غسيل", "مغسلة", "laundry", "wash", "غسل")
_RESTAURANT_KEYWORDS = ("مطعم", "مقهى", "طلب #", "فاتورة #", "roof", "cafe", "pos")
_SALE_NUM_RE = re.compile(r"(?:طلب|فاتورة|invoice|#)\s*#?\s*(\d+)", re.IGNORECASE)


@dataclass
class BookingCashMovement:
    """حركة على حساب الحجز (مستحق / مدفوع / تخفيض / إرجاع / محفظة)."""

    kind: str  # payment | refund | charge | charge_reduction | wallet | prepaid
    created_at: datetime | None
    amount: Decimal
    label: str
    note: str | None = None
    is_deposit: bool = False
    payment_id: int | None = None
    refund_id: int | None = None
    # عليه (+) يزيد ما على النزيل · له (−) يزيد ما له / يقلل المستحق
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    running_balance: Decimal = Decimal("0")
    # وسيلة الدفع/الصرف — للمدفوعات والإرجاعات
    method_label: str | None = None
    method_kind: str | None = None  # CASH | BANK | OTHER
    proof_filename: str | None = None
    # فاتورة مطعم/مغسلة مربوطة — للعرض والطباعة من كشف الحركة
    sale_id: int | None = None


@dataclass
class PaymentMeansBreakdown:
    """تفصيل ما دُفع كاش / مصرف على الحجز (صافي بعد الإرجاعات)."""

    cash_paid: Decimal
    bank_paid: Decimal
    other_paid: Decimal
    cash_refunded: Decimal
    bank_refunded: Decimal
    other_refunded: Decimal
    lines: list[dict]

    @property
    def cash_net(self) -> Decimal:
        return (self.cash_paid - self.cash_refunded).quantize(Decimal("0.001"))

    @property
    def bank_net(self) -> Decimal:
        return (self.bank_paid - self.bank_refunded).quantize(Decimal("0.001"))

    @property
    def other_net(self) -> Decimal:
        return (self.other_paid - self.other_refunded).quantize(Decimal("0.001"))

    @property
    def total_paid(self) -> Decimal:
        return (self.cash_paid + self.bank_paid + self.other_paid).quantize(Decimal("0.001"))

    @property
    def total_refunded(self) -> Decimal:
        return (self.cash_refunded + self.bank_refunded + self.other_refunded).quantize(
            Decimal("0.001")
        )

    @property
    def total_net(self) -> Decimal:
        return (self.total_paid - self.total_refunded).quantize(Decimal("0.001"))


def _payment_method_meta(db: Session, payment_method_id: int | None) -> tuple[str | None, str | None]:
    """(اسم الوسيلة، النوع CASH/BANK/OTHER)."""
    if not payment_method_id:
        return None, None
    try:
        from modules.payments.models import PaymentMethod, PaymentMethodKind
        from modules.payments.service import payment_method_kind_matches

        pm = db.get(PaymentMethod, int(payment_method_id))
        if pm is None:
            return None, None
        label = (getattr(pm, "name_ar", None) or "").strip() or f"#{pm.id}"
        if payment_method_kind_matches(pm, PaymentMethodKind.CASH):
            kind = "CASH"
        elif payment_method_kind_matches(pm, PaymentMethodKind.BANK):
            kind = "BANK"
        else:
            kind = "OTHER"
        return label, kind
    except Exception:  # noqa: BLE001
        return None, None


def build_payment_means_breakdown(
    db: Session, booking: HotelBooking
) -> PaymentMeansBreakdown:
    """يجمع المدفوعات حسب كاش / مصرف لعرضها للاستقبال."""
    cash_p = bank_p = other_p = Decimal("0")
    cash_r = bank_r = other_r = Decimal("0")
    lines: list[dict] = []
    for pay in sorted(
        list(getattr(booking, "payments", None) or []),
        key=lambda p: int(getattr(p, "id", 0) or 0),
    ):
        amt = Decimal(str(pay.amount or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        label, kind = _payment_method_meta(db, getattr(pay, "payment_method_id", None))
        kind = kind or "OTHER"
        if kind == "CASH":
            cash_p += amt
        elif kind == "BANK":
            bank_p += amt
        else:
            other_p += amt
        refunded_sum = Decimal("0")
        try:
            for ref in list(getattr(pay, "refunds", None) or []):
                ramt = Decimal(str(ref.amount or 0)).quantize(Decimal("0.001"))
                if ramt <= 0:
                    continue
                refunded_sum += ramt
                # الإرجاع يُحسب على وسيلة الصرف إن وُجدت، وإلا وسيلة الدفعة الأصلية
                r_label, r_kind = _payment_method_meta(
                    db, getattr(ref, "payment_method_id", None) or pay.payment_method_id
                )
                r_kind = r_kind or kind
                if r_kind == "CASH":
                    cash_r += ramt
                elif r_kind == "BANK":
                    bank_r += ramt
                else:
                    other_r += ramt
                del r_label
        except Exception:  # noqa: BLE001
            pass
        kind_ar = {"CASH": "كاش", "BANK": "مصرف", "OTHER": "أخرى"}.get(kind, "أخرى")
        lines.append(
            {
                "payment_id": int(pay.id),
                "amount": amt,
                "refunded": refunded_sum.quantize(Decimal("0.001")),
                "remaining": (amt - refunded_sum).quantize(Decimal("0.001")),
                "method_label": label or "—",
                "method_kind": kind,
                "method_kind_ar": kind_ar,
                "is_deposit": bool(getattr(pay, "is_deposit", False)),
                "is_refunded": bool(getattr(pay, "is_refunded", False)),
                "created_at": getattr(pay, "created_at", None),
                "proof_filename": (getattr(pay, "proof_filename", None) or "").strip()
                or None,
            }
        )
    return PaymentMeansBreakdown(
        cash_paid=cash_p.quantize(Decimal("0.001")),
        bank_paid=bank_p.quantize(Decimal("0.001")),
        other_paid=other_p.quantize(Decimal("0.001")),
        cash_refunded=cash_r.quantize(Decimal("0.001")),
        bank_refunded=bank_r.quantize(Decimal("0.001")),
        other_refunded=other_r.quantize(Decimal("0.001")),
        lines=lines,
    )


_KIND_SORT = {
    "charge": 0,
    "payment": 1,
    "charge_reduction": 2,
    "refund": 3,
    "prepaid": 4,
    "wallet": 5,
}


def _movement_sort_key(m: BookingCashMovement):
    ts = m.created_at
    kind_ord = _KIND_SORT.get(m.kind, 9)
    if ts is None:
        return (1, 0.0, kind_ord)
    try:
        stamp = float(ts.timestamp())
    except Exception:
        stamp = 0.0
    return (0, stamp, kind_ord)


def _parse_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.001"))
    except Exception:
        return None


def build_payment_ledger(
    booking: HotelBooking,
) -> tuple[list[BookingCashMovement], Decimal, Decimal]:
    """سجل المدفوعات والإرجاعات النقدية فقط (للتوافق مع الشاشات القديمة)."""
    movements: list[BookingCashMovement] = []
    gross = Decimal("0")
    refunded = Decimal("0")
    payments = list(getattr(booking, "payments", None) or [])
    for pay in payments:
        amt = Decimal(str(pay.amount or 0)).quantize(Decimal("0.001"))
        gross += amt
        label = "عربون" if pay.is_deposit else "دفعة"
        movements.append(
            BookingCashMovement(
                kind="payment",
                created_at=pay.created_at,
                amount=amt,
                label=label,
                note=(pay.note or None),
                is_deposit=bool(pay.is_deposit),
                payment_id=int(pay.id) if getattr(pay, "id", None) else None,
                credit=amt,
                proof_filename=(getattr(pay, "proof_filename", None) or "").strip()
                or None,
            )
        )
        try:
            refund_rows = list(getattr(pay, "refunds", None) or [])
        except Exception:
            # جدول hotel_booking_payment_refunds قد يكون غير منشأ بعد على السيرفر
            refund_rows = []
        for ref in refund_rows:
            ramt = Decimal(str(ref.amount or 0)).quantize(Decimal("0.001"))
            refunded += ramt
            reason = (ref.reason or "").strip() or None
            movements.append(
                BookingCashMovement(
                    kind="refund",
                    created_at=ref.created_at,
                    amount=ramt,
                    label="إرجاع نقدي للنزيل",
                    note=reason,
                    payment_id=int(pay.id) if getattr(pay, "id", None) else None,
                    refund_id=int(ref.id) if getattr(ref, "id", None) else None,
                    debit=ramt,
                )
            )

    movements.sort(key=_movement_sort_key)
    running = Decimal("0")
    for m in movements:
        running = (running + m.debit - m.credit).quantize(Decimal("0.001"))
        m.running_balance = running
    return movements, gross.quantize(Decimal("0.001")), refunded.quantize(Decimal("0.001"))


def build_account_ledger(
    db: Session,
    booking: HotelBooking,
) -> tuple[list[BookingCashMovement], Decimal, Decimal]:
    """كشف حركة الحساب بالترتيب: مستحقات، مدفوعات، تخفيضات، إرجاعات، محفظة.

    الرصيد الجاري = ما على النزيل (موجب) أو ما له (سالب).
    """
    from modules.hotel.booking_models import HotelAuditLog

    movements: list[BookingCashMovement] = []
    gross = Decimal("0")
    refunded = Decimal("0")
    zero = Decimal("0")

    # --- مستحقات الإقامة (قبل التخفيض إن وُجدت مغادرة مبكرة) ---
    acc_actual = (
        Decimal(str(booking.accommodation_total or 0))
        - Decimal(str(booking.discount_amount or 0))
    ).quantize(Decimal("0.001"))
    acc_booked = acc_actual
    reduction_amt = zero
    reduction_at = None
    reduction_note = None

    try:
        audits = list(
            db.scalars(
                select(HotelAuditLog)
                .where(
                    HotelAuditLog.entity_type == "booking",
                    HotelAuditLog.entity_id == int(booking.id),
                    HotelAuditLog.action.in_(
                        (
                            "charge_reduction",
                            "early_departure",
                            "credit_to_wallet",
                            "prepaid_credit_applied",
                            "wallet_credit_applied",
                            "wallet_credit_reversed",
                        )
                    ),
                )
                .order_by(HotelAuditLog.id.asc())
            ).all()
        )
    except Exception:
        audits = []

    for row in audits:
        if row.action == "charge_reduction":
            old_acc = _parse_decimal(row.old_value)
            new_val = _parse_decimal(row.new_value)
            if old_acc is not None and new_val is not None and old_acc > new_val:
                # new_value = إجمالي الإقامة بعد التخفيض
                reduction_amt = (old_acc - new_val).quantize(Decimal("0.001"))
                reduction_at = row.created_at
                reduction_note = (row.reason or "").strip() or "تخفيض مستحقات (مغادرة مبكرة)"
                acc_booked = (old_acc - Decimal(str(booking.discount_amount or 0))).quantize(
                    Decimal("0.001")
                )
            elif new_val and new_val > 0:
                # توافق قديم: new_value = مبلغ التخفيض
                reduction_amt = new_val
                reduction_at = row.created_at
                reduction_note = (row.reason or "").strip() or "تخفيض مستحقات (مغادرة مبكرة)"
                if old_acc is not None and old_acc > acc_actual:
                    acc_booked = (old_acc - Decimal(str(booking.discount_amount or 0))).quantize(
                        Decimal("0.001")
                    )
        elif row.action == "early_departure" and reduction_amt <= 0:
            reduction_at = reduction_at or row.created_at

    # إن لم يُحفظ تخفيض في التدقيق — أعد حساب فرق الإقامة من الموعد المجدول
    if reduction_amt <= 0 and getattr(booking, "scheduled_check_out", None):
        planned = booking.planned_check_out
        if planned and booking.check_out and planned > booking.check_out:
            try:
                from modules.hotel.booking_service import _recalc_booking_accommodation

                booked_raw = _recalc_booking_accommodation(
                    db, booking, through_date=planned
                )
                disc = Decimal(str(booking.discount_amount or 0))
                acc_booked = (Decimal(str(booked_raw or 0)) - disc).quantize(Decimal("0.001"))
                if acc_booked > acc_actual + Decimal("0.0005"):
                    reduction_amt = (acc_booked - acc_actual).quantize(Decimal("0.001"))
                    reduction_note = "تخفيض ليالي ملغاة (مغادرة مبكرة)"
                    if reduction_at is None:
                        reduction_at = getattr(booking, "checked_out_at", None) or booking.created_at
            except Exception:
                pass

    stay_charge = acc_booked if reduction_amt > 0 else acc_actual
    if stay_charge > 0:
        stay_start = getattr(booking, "first_chargeable_night", None) or booking.check_in
        nights = max(0, (booking.check_out - stay_start).days)
        if nights <= 0:
            nights = 1
        if reduction_amt > 0 and getattr(booking, "scheduled_check_out", None):
            try:
                booked_nights = max(0, (booking.planned_check_out - stay_start).days)
                if booked_nights > nights:
                    nights = booked_nights
            except Exception:
                pass
        per_night = (stay_charge / Decimal(nights)).quantize(Decimal("0.001"))
        from modules.hotel.stay_rate_slices import (
            format_stay_rate_slices,
            parse_stay_rate_slices,
        )

        rate_parts = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
        rate_note = (
            format_stay_rate_slices(rate_parts)
            if len(rate_parts) > 1
            else f"سعر الليلة {per_night}"
        )
        movements.append(
            BookingCashMovement(
                kind="charge",
                created_at=booking.created_at or getattr(booking, "checked_in_at", None),
                amount=stay_charge,
                label=f"مستحق إقامة ({nights} ليلة)",
                note=rate_note,
                debit=stay_charge,
            )
        )

    # خدمات على الحجز — الإقامة/المخالفات/المطعم/المغسلة كمستحقات (عليه)
    # مهم: فواتير المطعم/المغسلة تظهر دائماً في حركة الحساب حتى لو تحمّلتها الشركة،
    # وإلا يظهر خصم المحفظة كـ«رصيد للنزيل» وهمي دون مقابل مدين.
    # استثناء: تكلفة الإفطار المشمولة (folio_side=HOTEL) — ليست على النزيل.
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast

    for svc in _list_booking_services(db, int(booking.id)):
        amt = Decimal(str(svc.line_total or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        if _is_hotel_cost_only_service(svc):
            continue
        try:
            svc_code = getattr(svc, "service_code", None)
        except Exception:  # noqa: BLE001
            svc_code = None
        svc_kind, svc_label, svc_sale_id = _service_folio_label(svc)
        if svc_sale_id:
            sale_obj = db.get(Sale, int(svc_sale_id))
            if sale_is_hotel_breakfast(db, sale_obj):
                continue
        is_invoice_charge = (
            svc_kind in ("laundry", "pos")
            or bool(svc_sale_id)
            or (
                isinstance(svc_code, str)
                and svc_code.strip().upper() in ("LAUNDRY", "RESTAURANT", "POS", "ROOM_CHARGE")
            )
        )
        if _svc_charged_to_guest(svc) is False and not is_invoice_charge:
            continue
        if is_violation_service(svc.name_ar, svc_code if isinstance(svc_code, str) else None):
            svc_label = f"مستحق مخالفة: {svc.name_ar}"
        elif svc_kind not in ("laundry", "pos") and not svc_sale_id:
            svc_label = f"مستحق خدمة: {svc.name_ar}"
        # تسمية أوضح عند تحميل الشركة (لا تغيّر كونها مديناً على كشف الحركة)
        if (
            is_invoice_charge
            and _svc_charged_to_guest(svc) is False
            and "(شركة)" not in svc_label
        ):
            # لا نضيف لاحقة — المطلوب نفس أسلوب فاتورة المطعم في الجدول
            pass
        movements.append(
            BookingCashMovement(
                kind="charge",
                created_at=svc.created_at,
                amount=amt,
                label=svc_label,
                debit=amt,
                sale_id=svc_sale_id,
            )
        )

    # رسوم مطعم/مغسلة غير المسوّاة (نفس منطق الفوليو — يشمل فواتير الشقة أثناء الإقامة)
    covered_sale_ids: set[int] = _service_sale_ids(db, int(booking.id))
    pending_move_charges: list[RoomCharge] = []
    for rc in list_open_room_charges_for_booking(db, int(booking.id), auto_link=True):
        sid = int(rc.sale_id)
        if sid in covered_sale_ids:
            continue
        if sale_is_hotel_breakfast(db, rc.sale):
            covered_sale_ids.add(sid)
            continue
        pending_move_charges.append(rc)
    move_dues = sale_outstanding_totals(
        db, [int(rc.sale_id) for rc in pending_move_charges]
    )
    for rc in pending_move_charges:
        sid = int(rc.sale_id)
        due = move_dues.get(sid, Decimal("0"))
        if due <= 0:
            covered_sale_ids.add(sid)
            continue
        from modules.hotel.room_charge_admin import charge_event_at

        covered_sale_ids.add(sid)
        label = folio_pos_charge_description(
            db, rc.sale, sid, due, include_item_details=False
        )
        movements.append(
            BookingCashMovement(
                kind="charge",
                created_at=charge_event_at(rc) or rc.created_at,
                amount=due,
                label=label,
                debit=due.quantize(Decimal("0.001")),
                sale_id=sid,
            )
        )

    # فواتير مربوطة بالحجز بلا قيد شقة مفتوح (نفس مستحق كشف الحساب)
    orphan_sales: list[Sale] = []
    try:
        orphan_sales = list(
            db.scalars(
                select(Sale)
                .options(*_sale_folio_load_options())
                .where(
                    Sale.booking_id == int(booking.id),
                    Sale.status == SaleStatus.COMPLETED,
                )
            ).all()
        )
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        orphan_sales = []
    pending_orphan_moves: list[Sale] = []
    for sale in orphan_sales:
        sid = int(sale.id)
        if sid in covered_sale_ids:
            continue
        if sale_is_hotel_breakfast(db, sale):
            continue
        pending_orphan_moves.append(sale)
    orphan_move_dues = sale_outstanding_totals(
        db, [int(s.id) for s in pending_orphan_moves]
    )
    for sale in pending_orphan_moves:
        sid = int(sale.id)
        due = orphan_move_dues.get(sid, Decimal("0"))
        if due <= 0:
            continue
        covered_sale_ids.add(sid)
        label = folio_pos_charge_description(
            db, sale, sid, due, include_item_details=False
        )
        movements.append(
            BookingCashMovement(
                kind="charge",
                created_at=getattr(sale, "created_at", None),
                amount=due,
                label=label,
                debit=due.quantize(Decimal("0.001")),
                sale_id=sid,
            )
        )

    if reduction_amt > 0:
        movements.append(
            BookingCashMovement(
                kind="charge_reduction",
                created_at=reduction_at or booking.checked_out_at or booking.created_at,
                amount=reduction_amt,
                label="خصم من المستحق (ليالي ملغاة)",
                note=reduction_note,
                credit=reduction_amt,
            )
        )

    # مدفوعات وإرجاعات نقدية
    for pay in list(getattr(booking, "payments", None) or []):
        amt = Decimal(str(pay.amount or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        gross += amt
        pm_label, pm_kind = _payment_method_meta(db, getattr(pay, "payment_method_id", None))
        kind_ar = {"CASH": "كاش", "BANK": "مصرف", "OTHER": "أخرى"}.get(pm_kind or "", "")
        base_label = "عربون مدفوع" if pay.is_deposit else "مبلغ مدفوع"
        if kind_ar:
            base_label = f"{base_label} — {kind_ar}"
        if pm_label:
            base_label = f"{base_label} ({pm_label})"
        movements.append(
            BookingCashMovement(
                kind="payment",
                created_at=pay.created_at,
                amount=amt,
                label=base_label,
                note=(pay.note or None),
                is_deposit=bool(pay.is_deposit),
                payment_id=int(pay.id) if getattr(pay, "id", None) else None,
                credit=amt,
                method_label=pm_label,
                method_kind=pm_kind,
                proof_filename=(getattr(pay, "proof_filename", None) or "").strip()
                or None,
            )
        )
        try:
            refund_rows = list(getattr(pay, "refunds", None) or [])
        except Exception:
            refund_rows = []
        for ref in refund_rows:
            ramt = Decimal(str(ref.amount or 0)).quantize(Decimal("0.001"))
            if ramt <= 0:
                continue
            refunded += ramt
            r_pm = getattr(ref, "payment_method_id", None) or pay.payment_method_id
            r_label, r_kind = _payment_method_meta(db, r_pm)
            r_kind_ar = {"CASH": "كاش", "BANK": "مصرف", "OTHER": "أخرى"}.get(r_kind or "", "")
            r_base = "إرجاع للنزيل"
            if r_kind_ar:
                r_base = f"{r_base} — {r_kind_ar}"
            if r_label:
                r_base = f"{r_base} ({r_label})"
            movements.append(
                BookingCashMovement(
                    kind="refund",
                    created_at=ref.created_at,
                    amount=ramt,
                    label=r_base,
                    note=(ref.reason or "").strip() or None,
                    payment_id=int(pay.id) if getattr(pay, "id", None) else None,
                    refund_id=int(ref.id) if getattr(ref, "id", None) else None,
                    debit=ramt,
                    method_label=r_label,
                    method_kind=r_kind,
                )
            )

    # ترحيل للمحفظة / استخدام رصيد مسبق من التدقيق
    # لا نعرض خصم محفظة أُلغي لاحقاً (كان يظهر الوجبة كـ «له» بالخطأ)
    reversed_wallet_left = Decimal("0")
    for row in audits:
        if row.action == "wallet_credit_reversed":
            ramt = _parse_decimal(row.new_value)
            if ramt and ramt > 0:
                reversed_wallet_left += ramt

    for row in audits:
        amt = _parse_decimal(row.new_value)
        if not amt or amt <= 0:
            continue
        if row.action == "credit_to_wallet":
            movements.append(
                BookingCashMovement(
                    kind="wallet",
                    created_at=row.created_at,
                    amount=amt,
                    label="ترحيل رصيد إلى محفظة العميل (خصم من رصيد الحجز)",
                    note=(row.reason or "").strip() or None,
                    debit=amt,
                )
            )
        elif row.action == "wallet_credit_applied":
            reason = (row.reason or "").strip()
            is_auto_cover = "خصم تلقائي من المحفظة لتغطية متبقي الحجز" in reason
            if is_auto_cover and reversed_wallet_left > 0:
                skip = min(amt, reversed_wallet_left)
                reversed_wallet_left = (reversed_wallet_left - skip).quantize(
                    Decimal("0.001")
                )
                amt = (amt - skip).quantize(Decimal("0.001"))
                if amt <= 0:
                    continue
            movements.append(
                BookingCashMovement(
                    kind="prepaid",
                    created_at=row.created_at,
                    amount=amt,
                    label="خصم من محفظة العميل على الحجز",
                    note=(row.reason or "").strip() or None,
                    credit=amt,
                )
            )
        elif row.action == "prepaid_credit_applied":
            movements.append(
                BookingCashMovement(
                    kind="prepaid",
                    created_at=row.created_at,
                    amount=amt,
                    label="استخدام رصيد الحجز لتسوية فاتورة",
                    note=(row.reason or "").strip() or None,
                    debit=amt,
                )
            )
        elif row.action == "wallet_credit_reversed":
            # أُسقطت مع خصم المحفظة الملغى أعلاه — لا سطر منفصل
            continue

    movements.sort(key=_movement_sort_key)
    running = Decimal("0")
    for m in movements:
        running = (running + m.debit - m.credit).quantize(Decimal("0.001"))
        m.running_balance = running

    return movements, gross.quantize(Decimal("0.001")), refunded.quantize(Decimal("0.001"))


@dataclass
class BreakfastHotelCostRow:
    """سطر إفطار كتكلفة فندق — للعرض المنفصل فقط (لا يدخل كشف النزيل)."""

    sale_id: int | None
    amount: Decimal
    label: str
    status: str  # settled | pending
    created_at: datetime | None = None


def list_booking_breakfast_hotel_costs(
    db: Session, booking: HotelBooking
) -> tuple[list[BreakfastHotelCostRow], Decimal]:
    """وجبات الإفطار المرتبطة بالحجز كتكلفة فندق (مسوّاة أو معلّقة)."""
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast

    rows: list[BreakfastHotelCostRow] = []
    seen: set[int] = set()
    total = Decimal("0")

    for svc in _list_booking_services(db, int(booking.id)):
        amt = Decimal(str(svc.line_total or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        sid = int(svc.sale_id) if getattr(svc, "sale_id", None) else None
        is_bf = False
        if _is_hotel_cost_only_service(svc):
            is_bf = True
        elif sid:
            sale_obj = db.get(Sale, sid)
            is_bf = sale_is_hotel_breakfast(db, sale_obj)
        if not is_bf:
            continue
        if sid:
            seen.add(sid)
        total += amt
        label = (svc.name_ar or "").strip() or (
            f"إفطار مشمول — فاتورة #{sid}" if sid else "إفطار مشمول"
        )
        rows.append(
            BreakfastHotelCostRow(
                sale_id=sid,
                amount=amt,
                label=label,
                status="settled",
                created_at=getattr(svc, "created_at", None),
            )
        )

    pending_bf: list[RoomCharge] = []
    for rc in list_open_room_charges_for_booking(db, int(booking.id), auto_link=True):
        sid = int(rc.sale_id)
        if sid in seen:
            continue
        from modules.hotel.breakfast_settle import pending_mixed_breakfast_cost

        mixed_due = pending_mixed_breakfast_cost(db, rc.sale)
        if not sale_is_hotel_breakfast(db, rc.sale) and mixed_due <= Decimal("0.0005"):
            continue
        pending_bf.append(rc)
    bf_dues = sale_outstanding_totals(db, [int(rc.sale_id) for rc in pending_bf])
    for rc in pending_bf:
        sid = int(rc.sale_id)
        from modules.hotel.breakfast_settle import pending_mixed_breakfast_cost

        mixed_due = pending_mixed_breakfast_cost(db, rc.sale)
        due = (
            mixed_due
            if mixed_due > Decimal("0.0005")
            else bf_dues.get(sid, Decimal("0")).quantize(Decimal("0.001"))
        )
        if due <= Decimal("0.0005"):
            continue
        seen.add(sid)
        total += due
        rows.append(
            BreakfastHotelCostRow(
                sale_id=sid,
                amount=due,
                label=f"إفطار معلّق — فاتورة #{sid}",
                status="pending",
                created_at=getattr(rc, "created_at", None),
            )
        )

    rows.sort(
        key=lambda r: (
            0 if r.status == "pending" else 1,
            -(r.created_at.timestamp() if r.created_at else 0),
        )
    )
    return rows, total.quantize(Decimal("0.001"))


def is_laundry_service(name: str | None) -> bool:
    text = (name or "").strip().lower()
    return any(k in text for k in LAUNDRY_KEYWORDS)


def is_violation_service(name: str | None, service_code: str | None = None) -> bool:
    """مخالفة / تلف / فقدان مواد — تُعرض عند لوحة المغادرة."""
    code = (service_code or "").strip().upper()
    if code in ("VIOLATION", "DAMAGE"):
        return True
    text = (name or "").strip().lower()
    if not text:
        return False
    keys = ("مخالفة", "اتلاف", "إتلاف", "تلف", "تالف", "فقدان", "damage", "violation")
    return any(k in text for k in keys)


def classify_booking_services_for_checkout(
    services: list | None,
) -> dict[str, list]:
    """تقسيم خدمات الحجز: مغسلة / مخالفات / أخرى — لوحة موظف الاستقبال عند المغادرة."""
    laundry: list = []
    violations: list = []
    other: list = []
    for svc in services or []:
        name = getattr(svc, "name_ar", None)
        try:
            code = getattr(svc, "service_code", None)
        except Exception:  # noqa: BLE001
            code = None
        code_s = code if isinstance(code, str) else None
        if is_violation_service(name, code_s):
            violations.append(svc)
        elif is_laundry_service(name) or (
            code_s and code_s.strip().upper() == "LAUNDRY"
        ):
            laundry.append(svc)
        else:
            other.append(svc)
    return {
        "laundry": laundry,
        "violations": violations,
        "other": other,
    }


def _pos_charge_source_label(db: Session, sale: Sale) -> str:
    """مصدر الطلب للفاتورة — مطعم روف، مقهى، …"""
    from modules.sales.receipt_layout import build_receipt_sections
    from modules.settings.service import get_setting

    sections = build_receipt_sections(db, sale)
    roots = [
        s.root_title
        for s in sections
        if s.root_title and s.root_title not in ("غير مصنّف", "بدون فئة")
    ]
    if roots:
        unique = list(dict.fromkeys(roots))
        return unique[0] if len(unique) == 1 else " و ".join(unique[:2])

    store = (get_setting(db, "store_name", "") or "").strip()
    if store:
        return store

    if sale.context_type == SaleContext.ROOM:
        return "المطعم"
    if sale.context_type == SaleContext.TABLE:
        from modules.sales.service import sale_context_label_ar

        return sale_context_label_ar(sale, detailed=True)
    if sale.context_type == SaleContext.EXTERNAL:
        from modules.sales.service import sale_context_label_ar

        return sale_context_label_ar(sale, detailed=True)
    return "خدمة"


def _pos_charge_items_preview(sale: Sale, *, max_names: int = 2) -> str:
    names: list[str] = []
    for ln in sale.lines or []:
        prod = ln.product
        if prod and prod.name_ar:
            names.append(f"{prod.name_ar} ×{ln.quantity}")
    if not names:
        return ""
    head = "، ".join(names[:max_names])
    if len(names) > max_names:
        head += f" (+{len(names) - max_names})"
    return head


def folio_pos_charge_description(
    db: Session,
    sale: Sale | None,
    sale_id: int,
    due: Decimal,
    *,
    include_item_details: bool = False,
) -> str:
    """وصف بند POS على فاتورة الحجز — رقم الفاتورة فقط (بدون أصناف)."""
    _ = (due, include_item_details)
    if sale is None and sale_id:
        sale = db.get(Sale, int(sale_id))
    if sale is not None:
        try:
            for line in list(getattr(sale, "lines", None) or []):
                pname = ""
                try:
                    prod = getattr(line, "product", None)
                    pname = (getattr(prod, "name_ar", None) or "") if prod else ""
                except Exception:  # noqa: BLE001
                    pname = ""
                if is_laundry_service(pname) or is_laundry_service(
                    getattr(line, "line_note", None)
                ):
                    return f"فاتورة مغسلة #{int(sale_id)}"
        except Exception:  # noqa: BLE001
            pass
    # اسم البيع أو المصدر قد يشير للمغسلة
    try:
        if sale is not None and is_laundry_service(
            getattr(sale, "note", None) or ""
        ):
            return f"فاتورة مغسلة #{int(sale_id)}"
    except Exception:  # noqa: BLE001
        pass
    return f"فاتورة مطعم #{int(sale_id)}"


@dataclass
class FolioLine:
    kind: str
    description: str
    amount: Decimal
    ref_id: int | None = None
    #: لربط إعادة طباعة فاتورة المطعم/المغسلة من فاتورة الحجز
    sale_id: int | None = None
    folio_side: str = "GUEST"  # COMPANY | GUEST | SHARED


@dataclass
class SideFolio:
    """حساب فرعي: شركة أو نزيل."""

    side: str  # COMPANY | GUEST
    label: str
    total: Decimal
    lines: list[FolioLine]


@dataclass
class FolioSummary:
    accommodation: Decimal
    pos_charges: Decimal
    services: Decimal
    discount: Decimal
    paid: Decimal
    total: Decimal
    balance: Decimal
    lines: list[FolioLine]
    company_folio: SideFolio | None = None
    guest_folio: SideFolio | None = None
    company_total: Decimal = Decimal("0")
    guest_total: Decimal = Decimal("0")


@dataclass
class GuestAccountSummary:
    """حساب الزبون — ما عليه وما له."""

    total_charges: Decimal
    total_paid: Decimal
    deposit: Decimal
    amount_due: Decimal
    amount_credit: Decimal
    balance: Decimal


@dataclass
class PartyAccount:
    """رصيد جهة واحدة: شركة أو نزيل."""

    side: str  # COMPANY | GUEST
    label: str
    charges: Decimal
    paid: Decimal
    due: Decimal
    credit: Decimal
    balance: Decimal


@dataclass
class BookingPartyAccounts:
    company: PartyAccount
    guest: PartyAccount
    has_company: bool


def allocate_paid_to_sides(
    company_total: Decimal,
    guest_total: Decimal,
    paid: Decimal,
) -> tuple[Decimal, Decimal]:
    """يوزّع المدفوع: شركة أولاً ثم نزيل. أي فائض يبقى على حساب النزيل."""
    ct = Decimal(str(company_total or 0)).quantize(Decimal("0.001"))
    p = Decimal(str(paid or 0)).quantize(Decimal("0.001"))
    company_paid = min(p, ct)
    guest_paid = (p - company_paid).quantize(Decimal("0.001"))
    return company_paid, guest_paid


def _sum_folio_line_amounts(lines: list[FolioLine]) -> Decimal:
    return sum((Decimal(str(ln.amount or 0)) for ln in lines), Decimal("0")).quantize(
        Decimal("0.001")
    )


def _guest_domain_totals(folio: FolioSummary) -> tuple[Decimal, Decimal]:
    """(مستحقات النزيل — فندق، مستحقات النزيل — مطعم)."""
    hotel = _sum_folio_line_amounts(side_lines_for_scope(folio.guest_folio, "hotel"))
    rest = _sum_folio_line_amounts(side_lines_for_scope(folio.guest_folio, "restaurant"))
    return hotel, rest


def _allocate_scoped_guest_paid(
    folio: FolioSummary,
    scope: str,
    guest_scope_total: Decimal,
) -> Decimal:
    """يوزّع مدفوعات النزيل بين الفندق والمطعم — لا يُسند كله لحساب الفندق."""
    _, guest_paid_all = allocate_paid_to_sides(
        folio.company_total, folio.guest_total, folio.paid
    )
    hotel_g, rest_g = _guest_domain_totals(folio)
    hotel_gp = min(hotel_g, guest_paid_all).quantize(Decimal("0.001"))
    rest_gp = min(rest_g, max(Decimal("0"), guest_paid_all - hotel_gp)).quantize(
        Decimal("0.001")
    )
    g_total = Decimal(str(guest_scope_total or 0)).quantize(Decimal("0.001"))
    if scope == "hotel":
        return min(g_total, hotel_gp).quantize(Decimal("0.001"))
    if scope == "restaurant":
        return min(g_total, rest_gp).quantize(Decimal("0.001"))
    return min(g_total, guest_paid_all).quantize(Decimal("0.001"))


def _party_from_totals(side: str, label: str, charges: Decimal, paid: Decimal) -> PartyAccount:
    ch = Decimal(str(charges or 0)).quantize(Decimal("0.001"))
    pd = Decimal(str(paid or 0)).quantize(Decimal("0.001"))
    bal = (ch - pd).quantize(Decimal("0.001"))
    return PartyAccount(
        side=side,
        label=label,
        charges=ch,
        paid=pd,
        due=max(Decimal("0"), bal).quantize(Decimal("0.001")),
        credit=max(Decimal("0"), -bal).quantize(Decimal("0.001")),
        balance=bal,
    )


def build_party_accounts(db: Session, booking_id: int) -> BookingPartyAccounts:
    """رصيد الشركة ورصيد النزيل — بدون وعاء «محفظة حجز» منفصل."""
    folio = build_folio(db, booking_id)
    company_paid, guest_paid = allocate_paid_to_sides(
        folio.company_total, folio.guest_total, folio.paid
    )
    company = _party_from_totals("COMPANY", "حساب الشركة", folio.company_total, company_paid)
    guest = _party_from_totals("GUEST", "حساب النزيل", folio.guest_total, guest_paid)
    return BookingPartyAccounts(
        company=company,
        guest=guest,
        has_company=folio.company_total > Decimal("0.0005"),
    )


def _svc_charged_to_guest(svc: HotelBookingService) -> bool:
    try:
        return bool(svc.charged_to_guest)
    except Exception:  # noqa: BLE001
        return True


def _is_hotel_cost_only_service(svc: HotelBookingService) -> bool:
    """تكلفة فندق فقط (إفطار مشمول) — ليست على النزيل ولا الشركة كدين."""
    if _svc_charged_to_guest(svc) is not False:
        return False
    fs = (getattr(svc, "folio_side", None) or "").strip().upper()
    if fs == "HOTEL":
        return True
    try:
        ca = Decimal(str(getattr(svc, "company_amount", None) or 0))
        ga = Decimal(str(getattr(svc, "guest_amount", None) or 0))
    except Exception:  # noqa: BLE001
        ca = Decimal("0")
        ga = Decimal("0")
    # لقطات قديمة: charged_to_guest=False بلا folio_side HOTEL
    return ca <= Decimal("0.0005") and ga <= Decimal("0.0005")


def _sale_folio_load_options():
    from modules.catalog.models import Product
    from modules.sales.models import SaleLine

    return (
        selectinload(Sale.lines)
        .selectinload(SaleLine.product)
        .selectinload(Product.category),
    )


def _room_charge_folio_load_options():
    return (
        noload(RoomCharge.room),
        selectinload(RoomCharge.sale).options(*_sale_folio_load_options()),
    )


def _list_booking_services(db: Session, booking_id: int) -> list[HotelBookingService]:
    """خدمات الحجز — ترجع فارغة إن نقصت أعمدة مُرقَّعة حديثاً على السيرفر."""
    cache = db.info.setdefault("_booking_services_cache", {})
    hit = cache.get(int(booking_id))
    if isinstance(hit, list):
        return list(hit)
    try:
        from sqlalchemy.orm import undefer

        rows = list(
            db.scalars(
                select(HotelBookingService)
                .where(HotelBookingService.booking_id == int(booking_id))
                .options(undefer("*"))
            ).all()
        )
        cache[int(booking_id)] = rows
        return list(rows)
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return []


def checkout_service_groups_for_booking(db: Session, booking_id: int) -> dict[str, list]:
    """خدمات الحجز مقسّمة للمغادرة: مغسلة / مخالفات / أخرى."""
    return classify_booking_services_for_checkout(_list_booking_services(db, booking_id))


def _booking_services_total(db: Session, booking_id: int) -> Decimal:
    """إجمالي الخدمات على النزيل فقط (يستثني تكلفة الإفطار المشمولة)."""
    total = Decimal("0")
    for svc in _list_booking_services(db, booking_id):
        if _svc_charged_to_guest(svc) is False:
            continue
        total += Decimal(str(svc.line_total or 0))
    return total.quantize(Decimal("0.001"))


def list_open_room_charges_for_booking(
    db: Session,
    booking_id: int,
    *,
    auto_link: bool = True,
) -> list[RoomCharge]:
    """فواتير المطعم/الشقة المفتوحة المرتبطة بالحجز أو بالشقة أثناء الإقامة.

    المستحق واحد: إقامة + وجبات + خدمات. لا ننقل فاتورة مربوطة بحجز آخر إلى هذا
    الحجز (كان يُفرّغ إيصال الحجز السابق فيظهر «خالص» وعليه مستحق مطعم).

    أثناء CHECKED_IN تُحسب فواتير الشقة غير المربوطة (``booking_id IS NULL``)
    ضمن حساب النزيل — **فقط إن كان تاريخ البيع ضمن فترة الإقامة** (من يوم الوصول).
    """
    from modules.hotel.room_charge_admin import charge_in_stay_window

    cache = db.info.setdefault("_open_room_charges_cache", {})
    cache_key = (int(booking_id), bool(auto_link))
    cached_rows = cache.get(cache_key)
    if isinstance(cached_rows, list):
        return list(cached_rows)

    booking = db.get(HotelBooking, booking_id)
    if booking is None:
        return []

    room_id = int(booking.room_id) if booking.room_id else None
    checked_in = booking.booking_status == BookingStatus.CHECKED_IN
    bid = int(booking_id)

    seen: set[int] = set()
    out: list[RoomCharge] = []

    def _add(rows: list[RoomCharge], *, require_stay_window: bool = True) -> None:
        for rc in rows:
            rid = int(rc.id)
            if rid in seen:
                continue
            # لا تسرق فاتورة حجز آخر
            other = getattr(rc, "booking_id", None)
            if other is not None and int(other) != bid:
                continue
            # فُصلت صراحةً — لا تُحسب في الدين ولا تُعاد تلقائياً
            from modules.hotel.room_charge_admin import room_charge_was_explicitly_detached

            if room_charge_was_explicitly_detached(rc):
                continue
            # المربوط صراحةً بهذا الحجز يُحسب دائماً (حتى لو UTC≠تاريخ محلي عند منتصف الليل)
            if require_stay_window and not charge_in_stay_window(rc, booking):
                continue
            seen.add(rid)
            out.append(rc)

    # 1) مربوط صراحةً بهذا الحجز — بلا فلتر نافذة الإقامة
    _add(
        list(
            db.scalars(
                select(RoomCharge).options(*_room_charge_folio_load_options()).where(
                    RoomCharge.is_settled.is_(False),
                    RoomCharge.booking_id == bid,
                )
            ).all()
        ),
        require_stay_window=False,
    )

    # 2) فاتورة البيع مربوطة بالحجز لكن قيد الشقة بلا booking_id
    sale_ids: list[int] = []
    try:
        sale_ids = list(
            db.scalars(select(Sale.id).where(Sale.booking_id == bid)).all()
        )
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        sale_ids = []
    if sale_ids:
        _add(
            list(
                db.scalars(
                    select(RoomCharge).options(*_room_charge_folio_load_options()).where(
                        RoomCharge.is_settled.is_(False),
                        RoomCharge.sale_id.in_(sale_ids),
                    )
                ).all()
            ),
            require_stay_window=False,
        )

    # 3) أثناء الإقامة فقط: فواتير الشقة غير المربوطة بأي حجز
    # (بعد المغادرة لا نُلصق فواتير NULL بحجز قديم — حتى لا تختلط مع نزيل لاحق)
    if checked_in and room_id is not None:
        _add(
            list(
                db.scalars(
                    select(RoomCharge).options(*_room_charge_folio_load_options()).where(
                        RoomCharge.is_settled.is_(False),
                        RoomCharge.room_id == room_id,
                        RoomCharge.booking_id.is_(None),
                    )
                ).all()
            ),
            require_stay_window=True,
        )

    # تعمّدنا إيقاف الكتابة التلقائية لـ booking_id.
    # سابقاً كان auto_link يعيد لصق فواتير فُصلت عن الحجز عند فتح الصفحة إذا غاب وسم
    # الفصل، أو يربط فواتير شقة قديمة ضمن النافذة. الربط يتم عند قيد الفاتورة أو يدوياً.
    _ = auto_link  # يُبقى المعامل للتوافق مع المستدعين

    cache[cache_key] = list(out)
    return out

def _service_sale_ids(db: Session, booking_id: int) -> set[int]:
    ids: set[int] = set()
    for svc in _list_booking_services(db, booking_id):
        try:
            sid = svc.sale_id
        except Exception:  # noqa: BLE001
            # عمود sale_id قد يكون غير مُرقّع بعد على السيرفر
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            continue
        if sid is not None:
            ids.add(int(sid))
    return ids


def _pos_charges_total(
    db: Session,
    booking_id: int,
    *,
    pos_item_details: bool = False,
) -> tuple[Decimal, list[FolioLine]]:
    """إجمالي وجبات/طلبات الشقة غير المسدّدة ضمن مستحق الحجز الموحّد."""
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast

    charges = list_open_room_charges_for_booking(db, booking_id, auto_link=True)
    total = Decimal("0")
    lines: list[FolioLine] = []
    covered_sale_ids: set[int] = _service_sale_ids(db, booking_id)
    pending_charges: list[RoomCharge] = []
    for rc in charges:
        sid = int(rc.sale_id)
        # مسجّل مسبقاً كخدمة على الحجز (بعد تسوية فندق→مطعم) — لا تُحسب مرتين
        if sid in covered_sale_ids:
            continue
        # إفطار/تكلفة فندق: تبقى لتسوية الفندق↔المطعم — ليست على النزيل
        fs = (getattr(rc, "folio_side", None) or "").strip().upper()
        if fs == "HOTEL" or sale_is_hotel_breakfast(db, rc.sale):
            covered_sale_ids.add(sid)
            continue
        pending_charges.append(rc)
    dues = sale_outstanding_totals(
        db, [int(rc.sale_id) for rc in pending_charges]
    )
    for rc in pending_charges:
        sid = int(rc.sale_id)
        due = dues.get(sid, Decimal("0"))
        guest_due = room_charge_guest_liability(
            rc, due, sale_total=getattr(rc.sale, "total", None)
        )
        if guest_due <= 0:
            covered_sale_ids.add(sid)
            continue
        sale = rc.sale
        label = folio_pos_charge_description(
            db,
            sale,
            rc.sale_id,
            guest_due,
            include_item_details=pos_item_details,
        )
        total += guest_due
        covered_sale_ids.add(sid)
        lines.append(
            FolioLine(
                kind="pos",
                description=label,
                amount=guest_due,
                ref_id=rc.id,
                sale_id=sid,
            )
        )

    # فواتير مربوطة بالحجز بلا قيد شقة / أو قيد مسوّى بالخطأ وما زال عليها رصيد
    orphan_sales: list[Sale] = []
    try:
        orphan_sales = list(
            db.scalars(
                select(Sale)
                .options(*_sale_folio_load_options())
                .where(
                    Sale.booking_id == int(booking_id),
                    Sale.status == SaleStatus.COMPLETED,
                )
            ).all()
        )
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        orphan_sales = []
    booking_for_orphan = db.get(HotelBooking, int(booking_id))
    orphan_pending: list[Sale] = []
    for sale in orphan_sales:
        sid = int(sale.id)
        if sid in covered_sale_ids:
            continue
        if sale_is_hotel_breakfast(db, sale):
            continue
        # لا تُحسب فاتورة يتيمة بتاريخ خارج إقامة الحجز الحالي
        if booking_for_orphan is not None:
            from modules.hotel.room_charge_admin import sale_in_stay_window

            if not sale_in_stay_window(sale, booking_for_orphan):
                continue
        orphan_pending.append(sale)
    orphan_dues = sale_outstanding_totals(db, [int(s.id) for s in orphan_pending])
    orphan_charge_by_sale: dict[int, RoomCharge] = {}
    orphan_ids = [int(s.id) for s in orphan_pending]
    if orphan_ids:
        for rc_row in db.scalars(
            select(RoomCharge)
            .options(*_room_charge_folio_load_options())
            .where(RoomCharge.sale_id.in_(orphan_ids))
        ).all():
            if rc_row.sale_id is not None:
                orphan_charge_by_sale[int(rc_row.sale_id)] = rc_row
    for sale in orphan_pending:
        sid = int(sale.id)
        due = orphan_dues.get(sid, Decimal("0"))
        if due <= 0:
            continue
        # إن وُجد قيد شقة مفصول صراحةً — لا تُعاد عبر Sale.booking_id
        try:
            from modules.hotel.room_charge_admin import room_charge_was_explicitly_detached

            rc_orphan = orphan_charge_by_sale.get(sid)
            if rc_orphan is not None and room_charge_was_explicitly_detached(rc_orphan):
                if int(getattr(sale, "booking_id", 0) or 0) == int(booking_id):
                    sale.booking_id = None
                    db.flush()
                continue
        except Exception:  # noqa: BLE001
            pass
        label = folio_pos_charge_description(
            db,
            sale,
            sid,
            due,
            include_item_details=pos_item_details,
        )
        total += due
        covered_sale_ids.add(sid)
        lines.append(
            FolioLine(
                kind="pos",
                description=label,
                amount=due,
                ref_id=None,
                sale_id=sid,
            )
        )
    return total.quantize(Decimal("0.001")), lines


def _extract_sale_num(text: str) -> int | None:
    m = _SALE_NUM_RE.search(text or "")
    if not m:
        return None
    try:
        return int(m.group(1))
    except (TypeError, ValueError):
        return None


def _service_folio_label(svc: HotelBookingService) -> tuple[str, str, int | None]:
    """(kind, description, sale_id) — مختصر بدون تفاصيل أصناف."""
    sale_id: int | None = None
    try:
        raw = svc.sale_id
        if raw is not None:
            sale_id = int(raw)
    except Exception:  # noqa: BLE001
        sale_id = None
    name = (svc.name_ar or "").strip()
    if sale_id is None:
        sale_id = _extract_sale_num(name)

    try:
        svc_code = getattr(svc, "service_code", None)
    except Exception:  # noqa: BLE001
        svc_code = None
    if is_violation_service(name, svc_code if isinstance(svc_code, str) else None):
        return "violation", name or "مخالفة", None

    if is_laundry_service(name):
        if sale_id:
            return "laundry", f"فاتورة مغسلة #{sale_id}", sale_id
        return "laundry", "فاتورة مغسلة", None

    try:
        if isinstance(svc_code, str) and svc_code.strip().upper() == "LAUNDRY":
            if sale_id:
                return "laundry", f"فاتورة مغسلة #{sale_id}", sale_id
            return "laundry", "فاتورة مغسلة", None
    except Exception:  # noqa: BLE001
        pass

    low = name.lower()
    is_restaurant = any(k in low for k in _RESTAURANT_KEYWORDS)
    if sale_id and is_restaurant:
        return "pos", f"فاتورة مطعم #{sale_id}", sale_id
    if sale_id:
        # رقم فاتورة معروف — اعرضها كمطعم (طلبات الشقة) بدل «خدمة» عامة
        return "pos", f"فاتورة مطعم #{sale_id}", sale_id
    if is_restaurant:
        return "pos", "فاتورة مطعم", None
    return "service", name or "خدمة", None


def room_charge_guest_liability(rc, outstanding, *, sale_total=None) -> Decimal:
    """جزء قيد الشقة الذي على النزيل فقط.

    folio_side=HOTEL تكلفة داخلية فندق↔مطعم = صفر.
    COMPANY بلا نصيب نزيل = صفر.
    نصيب النزيل يُحسب من المتبقي الفعلي للفاتورة لا من Sale.total.
    """
    due = Decimal(str(outstanding or 0)).quantize(Decimal("0.001"))
    if due <= 0:
        return Decimal("0.000")
    fs = (getattr(rc, "folio_side", None) or "").strip().upper()
    if fs == "HOTEL":
        return Decimal("0.000")
    ga = getattr(rc, "guest_amount", None)
    ca = getattr(rc, "company_amount", None)
    if ga is not None or ca is not None:
        guest_alloc = Decimal(str(ga or 0)).quantize(Decimal("0.001"))
        if guest_alloc <= 0:
            return Decimal("0.000")
        gross = Decimal(str(sale_total if sale_total is not None else due)).quantize(
            Decimal("0.001")
        )
        if gross > 0 and guest_alloc < gross:
            share = (due * guest_alloc / gross).quantize(Decimal("0.001"))
            return share if share > 0 else Decimal("0.000")
        return min(guest_alloc, due).quantize(Decimal("0.001"))
    if fs == "COMPANY":
        return Decimal("0.000")
    if fs == "SHARED":
        return (due / Decimal(2)).quantize(Decimal("0.001"))
    return due


def _amt_side(obj, side: str, full: Decimal) -> Decimal:
    """مبلغ البند على جهة معينة."""
    try:
        ca = getattr(obj, "company_amount", None)
        ga = getattr(obj, "guest_amount", None)
        if ca is not None or ga is not None:
            if side == "COMPANY":
                return Decimal(str(ca or 0)).quantize(Decimal("0.001"))
            return Decimal(str(ga or 0)).quantize(Decimal("0.001"))
        fs = (getattr(obj, "folio_side", None) or "").upper()
        if fs == "HOTEL":
            # تكلفة فندق (إفطار مشمول) — لا تُحسب على النزيل ولا الشركة
            return Decimal("0")
        if fs == "COMPANY":
            return full if side == "COMPANY" else Decimal("0")
        if fs == "SHARED":
            # بدون تفصيل: نصف
            half = (full / 2).quantize(Decimal("0.001"))
            return half
        # GUEST / فارغ
        if side == "GUEST":
            return full
        return Decimal("0")
    except Exception:  # noqa: BLE001
        return full if side == "GUEST" else Decimal("0")


def _live_company_guest_split(
    db: Session,
    booking: HotelBooking,
    *,
    amount: Decimal,
    service_code: str | None,
    obj=None,
) -> tuple[Decimal, Decimal]:
    """توزيع حي حسب فئات الحجز — يصحّح لقطات قديمة حُفظت على النزيل بالخطأ."""
    from modules.hotel.company_cost_categories import (
        booking_covered_codes,
        company_covers_service,
        default_covered_codes,
    )

    full = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    if full <= 0:
        return Decimal("0"), Decimal("0")
    if obj is not None and (getattr(obj, "folio_side", None) or "").strip().upper() == "HOTEL":
        return Decimal("0"), Decimal("0")

    covered = booking_covered_codes(booking)
    payer = (getattr(booking, "booking_payer", None) or "").strip().upper()
    if not covered and (
        payer == "COMPANY" or getattr(booking, "company_customer_id", None)
    ):
        covered = default_covered_codes(db)

    code = (service_code or "").strip().upper()
    if not code and obj is not None:
        code = (getattr(obj, "service_code", None) or "").strip().upper()
    if not code:
        code = "POS_RESTAURANT"

    if covered or payer == "COMPANY":
        if company_covers_service(db, covered_codes=covered, service_code=code):
            return full, Decimal("0")
        return Decimal("0"), full

    if obj is not None:
        ca = _amt_side(obj, "COMPANY", full)
        ga = _amt_side(obj, "GUEST", full)
        if ca <= 0 and ga <= 0:
            fs = (getattr(obj, "folio_side", None) or "").strip().upper()
            if fs == "HOTEL":
                return Decimal("0"), Decimal("0")
            if fs == "COMPANY":
                return full, Decimal("0")
            ga = full
        return ca, ga
    return Decimal("0"), full


def clear_folio_cache(db: Session) -> None:
    if hasattr(db, "_folio_build_cache"):
        try:
            delattr(db, "_folio_build_cache")
        except Exception:  # noqa: BLE001
            setattr(db, "_folio_build_cache", {})


def build_folio(
    db: Session,
    booking_id: int,
    *,
    pos_item_details: bool = False,
) -> FolioSummary:
    booking = db.get(HotelBooking, booking_id)
    if booking is None:
        raise ValueError("الحجز غير موجود.")

    cache = getattr(db, "_folio_build_cache", None)
    if cache is None:
        cache = {}
        setattr(db, "_folio_build_cache", cache)
    cache_key = (
        int(booking_id),
        bool(pos_item_details),
        str(booking.paid_amount or 0),
        str(booking.accommodation_total or 0),
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return hit

    acc = Decimal(str(booking.accommodation_total or 0)) - Decimal(
        str(booking.discount_amount or 0)
    )
    # إجمالي ما يظهر في الحساب الكلي (شركة + نزيل)
    svc_guest_total = Decimal("0")
    svc_company_total = Decimal("0")
    pos_guest_total = Decimal("0")
    pos_company_total = Decimal("0")
    # Split loop below already lists open room charges; only fall back to
    # _pos_charges_total when that attribution yields nothing (legacy/orphan).
    pos_total = Decimal("0")
    _ = pos_item_details
    paid = Decimal(str(booking.paid_amount or 0))

    # توزيع الإقامة
    from modules.hotel.company_agreement_service import get_booking_rule
    from modules.hotel.company_cost_categories import (
        booking_covered_codes,
        company_covers_service,
    )

    stay_rule = get_booking_rule(db, booking_id, "ACCOMMODATION")
    covered = booking_covered_codes(booking)
    if covered or (getattr(booking, "booking_payer", None) or "").upper() == "COMPANY":
        stay_bearer = (
            "COMPANY"
            if company_covers_service(
                db, covered_codes=covered, service_code="ACCOMMODATION"
            )
            else "GUEST"
        )
    else:
        stay_bearer = (
            (stay_rule.bearer if stay_rule else None)
            or getattr(booking, "stay_payer", None)
            or getattr(booking, "booking_payer", None)
            or "GUEST"
        )
    stay_bearer = str(stay_bearer).upper()
    if stay_bearer == "COMPANY":
        acc_company, acc_guest = acc, Decimal("0")
    elif stay_bearer == "SHARED":
        half = (acc / 2).quantize(Decimal("0.001"))
        acc_company, acc_guest = half, (acc - half).quantize(Decimal("0.001"))
    else:
        acc_company, acc_guest = Decimal("0"), acc

    nights_shown = int(booking.nights or 0)
    if nights_shown <= 0 and acc > 0:
        nights_shown = 1
    lines: list[FolioLine] = []
    co_lines: list[FolioLine] = []
    gu_lines: list[FolioLine] = []
    if acc > 0:
        fl = FolioLine(
            kind="accommodation",
            description=f"إقامة {nights_shown} ليلة",
            amount=acc,
            folio_side=stay_bearer if stay_bearer in ("COMPANY", "GUEST", "SHARED") else "GUEST",
        )
        lines.append(fl)
        if acc_company > 0:
            co_lines.append(
                FolioLine(
                    kind="accommodation",
                    description=f"إقامة {nights_shown} ليلة",
                    amount=acc_company,
                    folio_side="COMPANY",
                )
            )
        if acc_guest > 0:
            gu_lines.append(
                FolioLine(
                    kind="accommodation",
                    description=f"إقامة {nights_shown} ليلة",
                    amount=acc_guest,
                    folio_side="GUEST",
                )
            )

    services = _list_booking_services(db, booking_id)
    service_sale_ids = [
        int(getattr(svc, "sale_id"))
        for svc in services
        if getattr(svc, "sale_id", None)
    ]
    service_sales = {
        int(sale.id): sale
        for sale in (
            db.scalars(
                select(Sale)
                .options(*_sale_folio_load_options())
                .where(Sale.id.in_(service_sale_ids))
            ).all()
            if service_sale_ids
            else []
        )
    }
    for svc in services:
        # تكلفة فندق فقط (إفطار مشمول) — لا تُدرج في كشف النزيل/الشركة
        if _is_hotel_cost_only_service(svc):
            continue
        kind, label, sale_id = _service_folio_label(svc)
        if sale_id:
            from modules.hotel.breakfast_settle import sale_is_hotel_breakfast

            if sale_is_hotel_breakfast(db, service_sales.get(int(sale_id))):
                continue
        # تكلفة فندق فقط
        if _svc_charged_to_guest(svc) is False:
            ca = _amt_side(svc, "COMPANY", Decimal(str(svc.line_total or 0)))
            ga = _amt_side(svc, "GUEST", Decimal(str(svc.line_total or 0)))
            # إذا كانت cost hotel فقط (لا company ولا guest) — تخطَّ
            if ca <= 0 and ga <= 0:
                # charged_to_guest False وقد تكون كلها شركة!
                fs = (getattr(svc, "folio_side", None) or "").upper()
                if fs == "HOTEL":
                    continue
                # legacy: included breakfast
                continue
        amt = Decimal(str(svc.line_total or 0))
        ca, ga = _live_company_guest_split(
            db,
            booking,
            amount=amt,
            service_code=getattr(svc, "service_code", None),
            obj=svc,
        )
        # legacy: لا company_amount — كله نزيل إذا charged_to_guest
        if ca <= 0 and ga <= 0 and _svc_charged_to_guest(svc) is not False:
            ga = amt
        svc_company_total += ca
        svc_guest_total += ga
        if ca > 0:
            co_lines.append(
                FolioLine(
                    kind=kind,
                    description=label,
                    amount=ca,
                    ref_id=svc.id,
                    sale_id=sale_id,
                    folio_side="COMPANY",
                )
            )
        if ga > 0:
            gu_lines.append(
                FolioLine(
                    kind=kind,
                    description=label,
                    amount=ga,
                    ref_id=svc.id,
                    sale_id=sale_id,
                    folio_side="GUEST",
                )
            )
            lines.append(
                FolioLine(
                    kind=kind,
                    description=label,
                    amount=ga,
                    ref_id=svc.id,
                    sale_id=sale_id,
                    folio_side="GUEST",
                )
            )
        elif ca > 0:
            # عرض بند الشركة أيضاً في القائمة الشاملة
            lines.append(
                FolioLine(
                    kind=kind,
                    description=f"{label} (شركة)",
                    amount=ca,
                    ref_id=svc.id,
                    sale_id=sale_id,
                    folio_side="COMPANY",
                )
            )

    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast

    covered = _service_sale_ids(db, booking_id)
    split_charges = []
    for rc in list_open_room_charges_for_booking(db, booking_id, auto_link=True):
        sid = int(rc.sale_id)
        if sid in covered:
            continue
        if sale_is_hotel_breakfast(db, rc.sale):
            continue
        fs = (getattr(rc, "folio_side", None) or "").strip().upper()
        if fs == "HOTEL":
            continue
        split_charges.append(rc)
    split_dues = sale_outstanding_totals(db, [int(rc.sale_id) for rc in split_charges])
    for rc in split_charges:
        sid = int(rc.sale_id)
        fs = (getattr(rc, "folio_side", None) or "").strip().upper()
        due = split_dues.get(sid, Decimal("0"))
        if due <= 0:
            continue
        covered.add(sid)
        code = (getattr(rc, "service_code", None) or "").strip().upper() or "POS_RESTAURANT"
        ca, ga = _live_company_guest_split(
            db,
            booking,
            amount=due,
            service_code=code,
            obj=rc,
        )
        if ca <= 0 and ga <= 0:
            if fs == "COMPANY":
                ca = due
            elif fs != "HOTEL":
                ga = room_charge_guest_liability(
                    rc, due, sale_total=getattr(rc.sale, "total", None)
                )
        pos_company_total += ca
        pos_guest_total += ga
        label = folio_pos_charge_description(
            db, rc.sale, sid, due, include_item_details=False
        )
        if ca > 0:
            co_lines.append(
                FolioLine(
                    kind="pos",
                    description=label,
                    amount=ca,
                    ref_id=rc.id,
                    sale_id=sid,
                    folio_side="COMPANY",
                )
            )
            lines.append(
                FolioLine(
                    kind="pos",
                    description=f"{label} (شركة)",
                    amount=ca,
                    ref_id=rc.id,
                    sale_id=sid,
                    folio_side="COMPANY",
                )
            )
        if ga > 0:
            gu_lines.append(
                FolioLine(
                    kind="pos",
                    description=label,
                    amount=ga,
                    ref_id=rc.id,
                    sale_id=sid,
                    folio_side="GUEST",
                )
            )
            lines.append(
                FolioLine(
                    kind="pos",
                    description=label,
                    amount=ga,
                    ref_id=rc.id,
                    sale_id=sid,
                    folio_side="GUEST",
                )
            )

    pos_sum = (pos_guest_total + pos_company_total).quantize(Decimal("0.001"))
    if pos_sum <= 0:
        pos_total, fallback_pos_lines = _pos_charges_total(
            db, booking_id, pos_item_details=False
        )
        if pos_total > 0 and pos_guest_total <= 0 and pos_company_total <= 0:
            pos_guest_total = pos_total
            pos_sum = pos_total
            for fl in fallback_pos_lines:
                lines.append(fl)
                gu_lines.append(
                    FolioLine(
                        kind=fl.kind,
                        description=fl.description,
                        amount=fl.amount,
                        ref_id=fl.ref_id,
                        sale_id=fl.sale_id,
                        folio_side="GUEST",
                    )
                )
    company_total = (acc_company + svc_company_total + pos_company_total).quantize(
        Decimal("0.001")
    )
    guest_total = (acc_guest + svc_guest_total + pos_guest_total).quantize(
        Decimal("0.001")
    )
    # الإجمالي الكلي = شركة + نزيل (وليس تكرار pos_total القديم إن وُزّع)
    total = (company_total + guest_total).quantize(Decimal("0.001"))
    # توافق: إن فشل التوزيع وكان total=0 مع acc>0 استخدم القديم
    if total <= 0 and (acc + pos_total) > 0:
        total = (acc + _booking_services_total(db, booking_id) + pos_total).quantize(
            Decimal("0.001")
        )
        guest_total = total
        company_total = Decimal("0")
    balance = (total - paid).quantize(Decimal("0.001"))
    svc_total = (svc_guest_total + svc_company_total).quantize(Decimal("0.001"))
    pos_sum = (pos_guest_total + pos_company_total).quantize(Decimal("0.001"))
    if pos_sum <= 0 and pos_total > 0:
        pos_sum = pos_total

    summary = FolioSummary(
        accommodation=acc,
        pos_charges=pos_sum if pos_sum > 0 else pos_total,
        services=svc_total,
        discount=Decimal(str(booking.discount_amount or 0)),
        paid=paid,
        total=total,
        balance=balance,
        lines=lines,
        company_folio=SideFolio(
            side="COMPANY",
            label="حساب الشركة",
            total=company_total,
            lines=co_lines,
        ),
        guest_folio=SideFolio(
            side="GUEST",
            label="حساب النزيل",
            total=guest_total,
            lines=gu_lines,
        ),
        company_total=company_total,
        guest_total=guest_total,
    )
    cache[cache_key] = summary
    return summary


@dataclass
class FolioDebtBreakdown:
    stay: Decimal
    laundry: Decimal
    restaurant: Decimal
    other_services: Decimal
    balance: Decimal


def folio_debt_breakdown(db: Session, booking_id: int) -> FolioDebtBreakdown:
    """تقسيم المتبقي غير المدفوع: إقامة → مغسلة → خدمات → مطعم."""
    folio = build_folio(db, booking_id)
    zero = Decimal("0")
    if folio.balance <= zero:
        return FolioDebtBreakdown(
            stay=zero, laundry=zero, restaurant=zero, other_services=zero, balance=zero
        )

    laundry_total = zero
    other_svc = zero
    for svc in _list_booking_services(db, booking_id):
        if _svc_charged_to_guest(svc) is False:
            continue
        amt = Decimal(str(svc.line_total or 0))
        if is_laundry_service(svc.name_ar):
            laundry_total += amt
        else:
            other_svc += amt
    laundry_total = laundry_total.quantize(Decimal("0.001"))
    other_svc = other_svc.quantize(Decimal("0.001"))

    paid = Decimal(str(folio.paid or 0))
    acc = Decimal(str(folio.accommodation or 0))

    stay_unpaid = max(zero, acc - paid)
    paid_after = max(zero, paid - acc)
    laundry_unpaid = max(zero, laundry_total - paid_after)
    paid_after = max(zero, paid_after - laundry_total)
    other_unpaid = max(zero, other_svc - paid_after)
    paid_after = max(zero, paid_after - other_svc)
    rest_unpaid = max(zero, Decimal(str(folio.pos_charges or 0)) - paid_after)

    return FolioDebtBreakdown(
        stay=stay_unpaid.quantize(Decimal("0.001")),
        laundry=laundry_unpaid.quantize(Decimal("0.001")),
        restaurant=rest_unpaid.quantize(Decimal("0.001")),
        other_services=other_unpaid.quantize(Decimal("0.001")),
        balance=folio.balance.quantize(Decimal("0.001")),
    )


def booking_balance_due(db: Session, booking_id: int) -> Decimal:
    """المبلغ المستحق على الحجز فقط — لا يُرجع رصيداً سالباً (دائن للزبون)."""
    bal = Decimal(str(build_folio(db, booking_id).balance or 0)).quantize(
        Decimal("0.001")
    )
    return max(Decimal("0"), bal).quantize(Decimal("0.001"))


def party_claimable_due(db: Session, booking: HotelBooking) -> Decimal:
    """مستحق جهة الإشعار (شركة أو نزيل) — بدون شرط التسكين."""
    from modules.hotel.notify_routing import NOTIFY_TO_COMPANY, resolve_booking_notify_target

    parties = build_party_accounts(db, int(booking.id))
    target = resolve_booking_notify_target(db, booking)
    if target.notify_to == NOTIFY_TO_COMPANY:
        return Decimal(str(parties.company.due or 0)).quantize(Decimal("0.001"))
    return Decimal(str(parties.guest.due or 0)).quantize(Decimal("0.001"))


def claimable_whatsapp_due(db: Session, booking: HotelBooking) -> Decimal:
    """مستحق مطالبة واتساب فقط: نزيل مسكّن وعليه دين حقيقي على جهة الإشعار.

    - مغادر / غير مسكّن → 0 (لا رسائل مطالبة بعد المغادرة).
    - تكلفة فندق (إفطار مشمول) مستبعدة من guest_total مسبقاً في الفوليو.
    - إن كان المستلم الشركة: مستحق حساب الشركة فقط.
    - إن كان المستلم النزيل: مستحق حساب النزيل فقط.
    """
    from modules.hotel.booking_models import BookingStatus

    st = getattr(booking.booking_status, "value", booking.booking_status)
    if str(st or "").strip().upper() != BookingStatus.CHECKED_IN.value:
        return Decimal("0.000")
    return party_claimable_due(db, booking)


def folio_auto_wallet_due(db: Session, booking: HotelBooking) -> Decimal:
    """المتبقي الذي يجوز خصمه تلقائياً من محفظة نزيل الحجز.

    حجز فردي بلا شركة: يُغطّى كل المتبقي.
    محفظة الشركة تُحسب عبر folio_party_wallet_due(party=COMPANY).
    """
    return folio_party_wallet_due(db, booking, party="guest")


def folio_party_wallet_due(
    db: Session,
    booking: HotelBooking,
    *,
    party: str,
) -> Decimal:
    """متبقي حساب الشركة أو النزيل القابل للتغطية من محفظة ذلك الطرف.

    محفظة الشركة تغطي كامل فاتورة كل شققها. محفظة الفرد تغطي فواتيره.
    """
    folio = build_folio(db, int(booking.id))
    paid = Decimal(str(folio.paid or 0)).quantize(Decimal("0.001"))
    company_total = Decimal(str(folio.company_total or 0)).quantize(Decimal("0.001"))
    guest_total = Decimal(str(folio.guest_total or 0)).quantize(Decimal("0.001"))
    company_id = getattr(booking, "company_customer_id", None)
    cust_id = getattr(booking, "customer_id", None)
    party_u = (party or "").strip().upper()

    if party_u == "COMPANY":
        if not company_id:
            return Decimal("0")
        # محفظة الشركة مصدر واحد لكل شققها: إقامة ومطعم ومغسلة.
        return max(Decimal("0"), Decimal(str(folio.balance or 0))).quantize(
            Decimal("0.001")
        )

    # guest
    if company_id and cust_id and int(company_id) == int(cust_id):
        # نفس العميل = الشركة: لا يُغطّى «حساب نزيل» منفصلاً هنا
        return Decimal("0")
    if company_id and cust_id and int(company_id) != int(cust_id):
        company_paid = min(paid, company_total)
        guest_paid = max(Decimal("0"), (paid - company_paid)).quantize(Decimal("0.001"))
        return max(Decimal("0"), (guest_total - guest_paid)).quantize(Decimal("0.001"))
    return max(Decimal("0"), Decimal(str(folio.balance or 0))).quantize(Decimal("0.001"))


@dataclass
class FolioDomainSlice:
    """حساب مجال واحد داخل كشف الحجز — فندق أو مطعم."""

    key: str  # hotel | restaurant
    label: str
    lines: list[FolioLine]
    total: Decimal
    paid: Decimal
    balance: Decimal
    amount_due: Decimal
    amount_credit: Decimal


def folio_line_is_restaurant(line: FolioLine) -> bool:
    return (getattr(line, "kind", None) or "") == "pos"


def folio_scope_from_domain(domain) -> str:
    """restaurant | hotel | all — حسب مجال عمل أمين الخزينة."""
    if domain is None:
        return "all"
    val = getattr(domain, "value", domain)
    key = str(val or "").strip().lower()
    if key == "restaurant":
        return "restaurant"
    if key == "hotel":
        return "hotel"
    return "all"


def side_lines_for_scope(side_folio, scope: str) -> list[FolioLine]:
    if side_folio is None or not getattr(side_folio, "lines", None):
        return []
    lines = list(side_folio.lines)
    if scope == "restaurant":
        return [ln for ln in lines if folio_line_is_restaurant(ln)]
    if scope == "hotel":
        return [ln for ln in lines if not folio_line_is_restaurant(ln)]
    return lines


def scoped_party_accounts(folio: FolioSummary, scope: str) -> BookingPartyAccounts:
    """رصيد الشركة/النزيل ضمن مجال واحد حتى لا يختلط إقامة بفواتير المطعم."""
    if scope not in ("restaurant", "hotel"):
        company_paid, guest_paid = allocate_paid_to_sides(
            folio.company_total, folio.guest_total, folio.paid
        )
        return BookingPartyAccounts(
            company=_party_from_totals(
                "COMPANY", "حساب الشركة", folio.company_total, company_paid
            ),
            guest=_party_from_totals(
                "GUEST", "حساب النزيل", folio.guest_total, guest_paid
            ),
            has_company=folio.company_total > Decimal("0.0005"),
        )
    c_lines = side_lines_for_scope(folio.company_folio, scope)
    g_lines = side_lines_for_scope(folio.guest_folio, scope)
    c_total = sum((Decimal(str(ln.amount or 0)) for ln in c_lines), Decimal("0")).quantize(
        Decimal("0.001")
    )
    g_total = sum((Decimal(str(ln.amount or 0)) for ln in g_lines), Decimal("0")).quantize(
        Decimal("0.001")
    )
    company_paid_all, _ = allocate_paid_to_sides(
        folio.company_total, folio.guest_total, folio.paid
    )
    c_paid = min(c_total, company_paid_all).quantize(Decimal("0.001"))
    g_paid = _allocate_scoped_guest_paid(folio, scope, g_total)
    return BookingPartyAccounts(
        company=_party_from_totals("COMPANY", "حساب الشركة", c_total, c_paid),
        guest=_party_from_totals("GUEST", "حساب النزيل", g_total, g_paid),
        has_company=c_total > Decimal("0.0005"),
    )


def folio_domain_slices(folio: FolioSummary) -> dict[str, FolioDomainSlice]:
    """يفصل إقامة/خدمات الفندق عن فواتير المطعم المطلوبة من الحجز."""
    rest_lines = [ln for ln in folio.lines if folio_line_is_restaurant(ln)]
    hotel_lines = [ln for ln in folio.lines if not folio_line_is_restaurant(ln)]
    rest_total = sum((Decimal(str(ln.amount or 0)) for ln in rest_lines), Decimal("0")).quantize(
        Decimal("0.001")
    )
    hotel_total = sum((Decimal(str(ln.amount or 0)) for ln in hotel_lines), Decimal("0")).quantize(
        Decimal("0.001")
    )
    paid = Decimal(str(folio.paid or 0)).quantize(Decimal("0.001"))
    hotel_paid = min(hotel_total, paid).quantize(Decimal("0.001"))
    rem_paid = (paid - hotel_paid).quantize(Decimal("0.001"))
    rest_paid = min(rest_total, rem_paid).quantize(Decimal("0.001"))
    surplus = (rem_paid - rest_paid).quantize(Decimal("0.001"))
    hotel_bal = (hotel_total - hotel_paid - surplus).quantize(Decimal("0.001"))
    rest_bal = (rest_total - rest_paid).quantize(Decimal("0.001"))

    return {
        "hotel": FolioDomainSlice(
            key="hotel",
            label="حساب الفندق — إقامة وخدمات",
            lines=hotel_lines,
            total=hotel_total,
            paid=hotel_paid,
            balance=hotel_bal,
            amount_due=max(Decimal("0"), hotel_bal).quantize(Decimal("0.001")),
            amount_credit=max(Decimal("0"), -hotel_bal).quantize(Decimal("0.001")),
        ),
        "restaurant": FolioDomainSlice(
            key="restaurant",
            label="فواتير المطعم المطلوبة من الفندق",
            lines=rest_lines,
            total=rest_total,
            paid=rest_paid,
            balance=rest_bal,
            amount_due=max(Decimal("0"), rest_bal).quantize(Decimal("0.001")),
            amount_credit=max(Decimal("0"), -rest_bal).quantize(Decimal("0.001")),
        ),
    }


def guest_account_from_slice(slice_: FolioDomainSlice) -> GuestAccountSummary:
    return GuestAccountSummary(
        total_charges=slice_.total,
        total_paid=slice_.paid,
        deposit=Decimal("0"),
        amount_due=slice_.amount_due,
        amount_credit=slice_.amount_credit,
        balance=slice_.balance,
    )


def build_guest_account(db: Session, booking_id: int) -> GuestAccountSummary:
    """ملخص حساب الزبون: المستحقات، المدفوعات، والرصيد (دائن/مدين)."""
    folio = build_folio(db, booking_id)
    booking = db.get(HotelBooking, booking_id)
    paid = folio.paid
    raw_deposit = Decimal(str(booking.deposit_amount or 0)) if booking else Decimal("0")
    # العربون المعروض لا يتجاوز صافي المدفوع المطبّق (بعد ترحيل/إرجاع)
    deposit = min(raw_deposit, paid).quantize(Decimal("0.001"))
    balance = folio.balance
    return GuestAccountSummary(
        total_charges=folio.total,
        total_paid=paid,
        deposit=deposit,
        amount_due=max(Decimal("0"), balance).quantize(Decimal("0.001")),
        amount_credit=max(Decimal("0"), -balance).quantize(Decimal("0.001")),
        balance=balance,
    )


def build_guest_account_effective(
    db: Session,
    booking_id: int,
    *,
    actual_departure: date | None = None,
) -> GuestAccountSummary:
    """
    رصيد موحّد للعرض: لنزيل مقيم يطابق معاينة تسوية المغادرة
    (نفس رقم «رصيد النزيل» / المتبقي) وليس فقط الإجمالي المخزّن للفترة الكاملة.
    """
    booking = db.get(HotelBooking, booking_id)
    if booking is None:
        raise ValueError("الحجز غير موجود.")
    base = build_guest_account(db, booking_id)
    if booking.booking_status != BookingStatus.CHECKED_IN:
        return base

    today = date.today()
    dep = actual_departure
    if dep is None:
        dep = today if today < booking.check_out else booking.check_out
    if dep < booking.check_in:
        dep = booking.check_in
    planned = booking.planned_check_out
    if dep > planned:
        dep = planned

    try:
        from modules.hotel.departure_settlement import preview_departure_settlement

        # Overstay: لا نقيّد التاريخ بالموعد — المعاينة تقبل التأخير
        if dep > booking.check_out:
            # الرصيد الرسمي الحالي (بما فيه ليالي overstay إن حُسبت)
            return base
        prev = preview_departure_settlement(db, booking, actual_departure=dep)
    except Exception:
        return base

    total = prev.folio_total_actual
    paid = prev.paid_amount
    balance = (total - paid).quantize(Decimal("0.001"))
    return GuestAccountSummary(
        total_charges=total,
        total_paid=paid,
        deposit=base.deposit,
        amount_due=prev.balance_due,
        amount_credit=prev.refund_due,
        balance=balance,
    )

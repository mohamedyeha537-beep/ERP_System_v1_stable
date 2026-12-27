"""تصحيح وسيلة دفع حجز فندق — حتى بعد إقفال الجلسة (قبل تسليم الخزينة)."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import HotelBookingPayment, HotelBookingPaymentRefund
from modules.hotel.shift_models import HotelShift, HotelShiftError, HotelShiftStatus
from modules.payments.models import PaymentMethod
from modules.payments.service import (
    assert_hotel_payment_method,
    is_hotel_reception_payment_method,
)
from modules.session_activity.models import DOMAIN_HOTEL
from modules.session_activity.service import log_session_event

_Q = Decimal("0.001")
_EPS = Decimal("0.001")


class HotelPaymentCorrectionError(Exception):
    pass


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(_Q)


def refresh_hotel_shift_totals_after_payment_correction(
    db: Session,
    shift: HotelShift,
    *,
    note_ar: str | None = None,
) -> HotelShift:
    """أعد حساب كاش/مصرف الجلسة بعد تصحيح وسيلة دفع.

    إن كان الفرق المعدود≈0 قبل التصحيح، نحدّث المعدود مع المتوقع حتى لا يظهر عجز وهمي.
    إن وُجد فرق عدّ حقيقي نُبقي المعدود كما هو ونحدّث المتوقع فقط.
    """
    from modules.hotel.shift_close_rows import resolve_hotel_shift_close_expectation
    from modules.hotel.shift_service import compute_shift_summary

    summary = compute_shift_summary(db, shift)
    shift.total_revenue = summary.total_revenue
    shift.total_expenses = summary.total_expenses
    shift.cash_collected = summary.cash_collected
    shift.bank_collected = summary.bank_collected
    shift.payment_count = summary.payment_count
    shift.expense_count = summary.expense_count

    if shift.status != HotelShiftStatus.CLOSED:
        if note_ar:
            extra = f" | {note_ar.strip()}"
            shift.closing_note = ((shift.closing_note or "") + extra).strip() or None
        return shift

    activity, exp_cash, exp_bank, _, _ = resolve_hotel_shift_close_expectation(
        db, shift, end_at=shift.closed_at, repair_opening=False
    )
    old_diff_c = _money(shift.cash_difference)
    old_diff_b = _money(shift.bank_difference)
    diffs_were_zero = abs(old_diff_c) < _EPS and abs(old_diff_b) < _EPS

    shift.expected_cash = exp_cash
    shift.expected_bank = exp_bank
    if diffs_were_zero or shift.counted_cash is None or shift.counted_bank is None:
        shift.counted_cash = exp_cash
        shift.counted_bank = exp_bank
    cnt_c = _money(shift.counted_cash)
    cnt_b = _money(shift.counted_bank)
    shift.cash_difference = (cnt_c - exp_cash).quantize(_Q)
    shift.bank_difference = (cnt_b - exp_bank).quantize(_Q)

    snap: dict = {}
    if shift.close_snapshot_json:
        try:
            snap = json.loads(shift.close_snapshot_json) or {}
        except (TypeError, ValueError, json.JSONDecodeError):
            snap = {}
    if not snap and hasattr(activity, "to_dict"):
        snap = activity.to_dict()
    snap["expected_cash"] = str(exp_cash)
    snap["expected_bank"] = str(exp_bank)
    snap["system_expected_cash"] = str(exp_cash)
    snap["system_expected_bank"] = str(exp_bank)
    snap["booking_payments_cash"] = str(
        getattr(activity, "booking_payments_cash", summary.cash_collected)
    )
    snap["booking_payments_bank"] = str(
        getattr(activity, "booking_payments_bank", summary.bank_collected)
    )
    shift.close_snapshot_json = json.dumps(snap, ensure_ascii=False)

    if note_ar:
        extra = f" | {note_ar.strip()}"
        shift.closing_note = ((shift.closing_note or "") + extra).strip() or None
    return shift


def correct_hotel_booking_payment_method(
    db: Session,
    payment_id: int,
    new_payment_method_id: int,
    *,
    user_id: int | None,
    reason: str | None = None,
) -> HotelBookingPayment:
    """صحّح وسيلة قبض حجز (كاش ↔ مصرف استقبال) مع GL وتحديث أرصدة الجلسة."""
    from modules.gl.posting import GlPostingError, reclassify_posted_hotel_booking_payment
    from modules.payments.service import PaymentsError

    hp = db.get(
        HotelBookingPayment,
        payment_id,
        with_for_update=True,
        populate_existing=True,
    )
    if hp is None:
        raise HotelPaymentCorrectionError("دفعة الحجز غير موجودة.")
    if hp.payment_method_id is None:
        raise HotelPaymentCorrectionError("الدفعة بلا وسيلة دفع.")
    if bool(getattr(hp, "is_refunded", False)):
        raise HotelPaymentCorrectionError("لا يمكن تصحيح دفعة مُرجَعة بالكامل.")

    refunded = db.scalar(
        select(HotelBookingPaymentRefund.id)
        .where(HotelBookingPaymentRefund.payment_id == hp.id)
        .limit(1)
    )
    if refunded is not None:
        raise HotelPaymentCorrectionError(
            "لا يمكن تصحيح وسيلة دفع عليها مرتجع — عالج المرتجع أولاً."
        )

    old_id = int(hp.payment_method_id)
    if old_id == int(new_payment_method_id):
        raise HotelPaymentCorrectionError("وسيلة الدفع الجديدة مطابقة للحالية.")

    old_pm = db.get(PaymentMethod, old_id)
    if old_pm is None or not is_hotel_reception_payment_method(old_pm):
        raise HotelPaymentCorrectionError(
            "التصحيح متاح فقط لدفعات محفظة استقبال الفندق (كاش/مصرف)."
        )

    try:
        new_pm = assert_hotel_payment_method(
            db, new_payment_method_id, allow_restaurant=False, user=None
        )
    except PaymentsError as exc:
        raise HotelPaymentCorrectionError(str(exc)) from exc

    amount = _money(hp.amount)
    if amount <= 0:
        raise HotelPaymentCorrectionError("مبلغ الدفع غير صالح.")

    shift: HotelShift | None = None
    if hp.hotel_shift_id is not None:
        shift = db.get(
            HotelShift,
            int(hp.hotel_shift_id),
            with_for_update=True,
            populate_existing=True,
        )
        if shift is None:
            raise HotelPaymentCorrectionError("جلسة الاستقبال المرتبطة غير موجودة.")
        if (
            shift.status == HotelShiftStatus.CLOSED
            and getattr(shift, "treasury_handoff_at", None) is not None
        ):
            raise HotelPaymentCorrectionError(
                "تم تسليم الخزينة لهذه الجلسة. ألغِ اعتماد التسليم أولاً ثم صحّح الوسيلة."
            )

    reason_s = (reason or "").strip()[:300]
    note_bits = [
        f"تصحيح وسيلة دفع حجز #{hp.booking_id} دفعة #{hp.id}: "
        f"{old_pm.name_ar} ← {new_pm.name_ar} ({amount} د.ل)"
    ]
    if reason_s:
        note_bits.append(f"السبب: {reason_s}")

    with db.begin_nested():
        event = log_session_event(
            db,
            domain=DOMAIN_HOTEL,
            action="audit",
            shift_id=hp.hotel_shift_id,
            actor_user_id=user_id,
            entity_type="hotel_booking_payment",
            entity_id=hp.id,
            summary_ar=note_bits[0][:400],
            before={"payment_method_id": old_id, "amount": str(amount)},
            after={"payment_method_id": new_pm.id, "amount": str(amount)},
            meta={
                "booking_id": hp.booking_id,
                "reason": reason_s or None,
                "hotel_shift_id": hp.hotel_shift_id,
            },
        )
        if event is None:
            raise HotelPaymentCorrectionError("تعذّر حفظ سجل تصحيح وسيلة الدفع.")
        try:
            reclassify_posted_hotel_booking_payment(
                db, hp, new_pm.id, event.id, user_id=user_id
            )
        except GlPostingError as exc:
            raise HotelPaymentCorrectionError(str(exc)) from exc
        hp.payment_method_id = new_pm.id
        db.flush()
        if shift is not None:
            try:
                refresh_hotel_shift_totals_after_payment_correction(
                    db, shift, note_ar=" ".join(note_bits)
                )
            except HotelShiftError as exc:
                raise HotelPaymentCorrectionError(str(exc)) from exc
            db.flush()

    return hp

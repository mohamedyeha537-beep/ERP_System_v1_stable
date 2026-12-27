"""تسوية المغادرة — الرصيد من نفس مصدر كشف الحساب (لا محفظة ثانية)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.datetime_local import now_local
from modules.hotel.booking_models import HotelBooking, BookingStatus
from modules.hotel.booking_service import BookingError
from modules.hotel.folio import build_folio, build_guest_account

Q = Decimal("0.001")


def billable_departure_date(
    db: Session,
    actual_departure: date,
    *,
    when: datetime | None = None,
) -> date:
    """تاريخ نهاية الإقامة للفوترة عند المغادرة.

    سياسة النظام (F-HTL-14): بعد نهاية السماح (افتراضياً 12:00+3س = 15:00)
    تُحسب ليلة يوم المغادرة ولا تُلغى — أي نهاية فوترة = اليوم التالي.
    قبل السماح: نهاية فوترة = تاريخ المغادرة الفعلي (كما كان).
    """
    if actual_departure is None:
        return actual_departure
    from modules.hotel.late_checkout import late_checkout_policy

    pol = late_checkout_policy(db)
    if not pol.enabled:
        return actual_departure
    instant = when or now_local()
    if instant.tzinfo is None:
        from app.datetime_local import store_timezone

        instant = instant.replace(tzinfo=store_timezone())
    # فقط عندما تكون لحظة المغادرة في نفس يوم التاريخ المختار وبعد السماح
    if instant.date() != actual_departure:
        return actual_departure
    if instant >= pol.grace_deadline(actual_departure):
        return actual_departure + timedelta(days=1)
    return actual_departure


@dataclass
class DepartureSettlementPreview:
    check_in: date
    scheduled_check_out: date
    actual_departure: date
    booked_nights: int
    stayed_nights: int
    cancelled_nights: int
    accommodation_booked: Decimal
    accommodation_actual: Decimal
    accommodation_saved: Decimal
    services_total: Decimal
    pos_total: Decimal
    discount: Decimal
    folio_total_booked: Decimal
    folio_total_actual: Decimal
    paid_amount: Decimal
    #: رصيد النزيل = guest_account.amount_credit (نفس رقم الشريط الأخضر)
    refund_due: Decimal
    #: متبقٍ = guest_account.amount_due
    balance_due: Decimal
    is_early_departure: bool
    #: تقدير فقط عند اختيار مغادرة مبكرة — لا يُعرض كرصيد رسمي
    projected_folio_total: Decimal
    projected_refund_due: Decimal
    projected_balance_due: Decimal

    def to_dict(self) -> dict:
        return {
            k: (str(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, date) else v)
            for k, v in asdict(self).items()
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    def to_audit_summary_ar(self) -> str:
        """ملخص قصير لسجل التدقيق — بدون JSON خام."""
        parts = [
            f"مغادرة {self.actual_departure}",
            f"{self.stayed_nights} ليلة",
        ]
        if self.is_early_departure and self.cancelled_nights > 0:
            parts.append(f"مبكرة (−{self.cancelled_nights} ليلة)")
        parts.append(f"إقامة {self.accommodation_actual} د.ل")
        paid = self.paid_amount
        if self.projected_refund_due > Decimal("0.0005"):
            parts.append(f"فائض متوقع {self.projected_refund_due} د.ل")
        elif self.refund_due > Decimal("0.0005"):
            parts.append(f"رصيد {self.refund_due} د.ل")
        elif self.balance_due > Decimal("0.0005"):
            parts.append(f"متبقٍ {self.balance_due} د.ل")
        else:
            parts.append(f"مدفوع {paid} د.ل · مسدّد")
        return " · ".join(str(p) for p in parts)[:400]


STAFF_NEVER_STAYED_BLOCK = (
    "«لم يسكن — استرداد كامل» ينقل ما دُفع إلى رصيد صرف. "
    "هذا القرار للإدارة فقط، ولم تُسجَّل المغادرة ولم تُمس الخزينة. "
    "تواصل مع المدير ليُبقي الفاتورة أو يسوّي الرصيد دون حركة خزينة."
)


def staff_checkout_block_reason(
    preview: DepartureSettlementPreview,
    *,
    never_stayed: bool,
) -> str | None:
    """سبب منع الاستقبال من المغادرة، أو None إن كانت الفاتورة تساوي المدفوع.

    الموظف لا يُنشئ رصيد صرف ولا ديناً جديداً. التسوية بدون أثر على الخزينة للأدمن.
    """
    if never_stayed:
        return STAFF_NEVER_STAYED_BLOCK
    credit = Decimal(str(preview.projected_refund_due or 0)).quantize(Q)
    due = Decimal(str(preview.projected_balance_due or 0)).quantize(Q)
    if credit > Decimal("0.0005"):
        return (
            f"هذه المغادرة ستُنشئ رصيد صرف قدره {credit} د.ل لأن المدفوع أكبر من الفاتورة. "
            "الاستقبال لا يسجّل هذا الرصيد. لم تُغلق المغادرة ولم تُمس الخزينة. "
            "تواصل مع الإدارة: إبقاء الليالي على الفاتورة، أو تسوية الرصيد دون حركة خزينة، "
            "أو صرف حقيقي من الخزينة."
        )
    if due > Decimal("0.0005"):
        return (
            f"هذه المغادرة ستُنشئ ديناً قدره {due} د.ل لأن الفاتورة أكبر من المدفوع. "
            "الاستقبال لا يسجّل هذا الدين. لم تُغلق المغادرة ولم تُمس الخزينة. "
            "حصّل الفرق حتى يتساوى المدفوع مع الفاتورة، أو تواصل مع الإدارة إن كان الرقم غير صحيح "
            "لتسويته دون إدخال مبلغ إلى الخزينة."
        )
    return None


def preview_departure_settlement(
    db: Session,
    booking: HotelBooking,
    *,
    actual_departure: date | None = None,
    never_stayed: bool = False,
    departure_at: datetime | None = None,
) -> DepartureSettlementPreview:
    """
    الرصيد الرسمي دائماً من build_guest_account (نفس المتغير في أعلى الصفحة).
    أرقام المغادرة المبكرة تُحسب كتقدير منفصل ولا تستبدل الرصيد الرسمي.
    المغادرة بعد الموعد المجدول (Overstay) مسموحة — لا تُرفض؛ الإقامة المسجّلة تبقى كما هي.
    never_stayed=True: إعفاء كل ليالي الإقامة (استرداد كامل للعربون ناقص خدمات/مطعم).
    بعد نهاية السماح (15:00): ليلة يوم المغادرة تُحسب ولا تُلغى.
    """
    if booking.booking_status not in (
        BookingStatus.CHECKED_IN,
        BookingStatus.CONFIRMED,
        BookingStatus.PENDING,
    ):
        raise BookingError("معاينة التسوية متاحة قبل المغادرة فقط.")
    departure = actual_departure or booking.check_out
    if departure < booking.check_in:
        raise BookingError("تاريخ المغادرة لا يمكن أن يكون قبل تاريخ الوصول.")

    try:
        from modules.hotel.late_checkout import ensure_overstay_nights_caught_up

        if booking.booking_status == BookingStatus.CHECKED_IN:
            ensure_overstay_nights_caught_up(db, booking, notify=False)
            db.refresh(booking)
    except Exception:  # noqa: BLE001
        pass

    folio = build_folio(db, booking.id)
    guest = build_guest_account(db, booking.id)

    when = departure_at or now_local()
    billable_out = (
        departure
        if never_stayed
        else billable_departure_date(db, departure, when=when)
    )

    scheduled_out = booking.planned_check_out
    booked_nights = max(0, (scheduled_out - booking.check_in).days)
    bill_nights = max(0, (booking.check_out - booking.check_in).days) or booked_nights
    raw_stayed = max(0, (billable_out - booking.check_in).days)
    same_day_use = billable_out == booking.check_in
    # ليالي الإقامة المعروضة: لا تقل عن المسجّل في الفاتورة عند التأخير
    stayed_nights = 1 if same_day_use else raw_stayed
    if bill_nights > 0 and billable_out <= booking.check_out:
        stayed_nights = min(stayed_nights, bill_nights)
    cancelled_nights = max(0, (booked_nights or bill_nights) - min(stayed_nights, bill_nights or stayed_nights))

    discount = Decimal(str(booking.discount_amount or 0)).quantize(Q)
    acc_booked = Decimal(str(booking.accommodation_total or 0)).quantize(Q)
    svc_total = Decimal(str(folio.services or 0)).quantize(Q)
    pos_total = Decimal(str(folio.pos_charges or 0)).quantize(Q)
    paid = Decimal(str(guest.total_paid or 0)).quantize(Q)
    folio_total = Decimal(str(guest.total_charges or 0)).quantize(Q)

    is_early = billable_out < booking.check_out or same_day_use
    is_late = departure > booking.check_out
    if never_stayed:
        stayed_nights = 0
        cancelled_nights = booked_nights or bill_nights
        acc_actual = Decimal("0")
        # إعفاء الإقامة فقط — المطعم/الخدمات تبقى
        projected_total = (svc_total + pos_total).quantize(Q)
        is_early = True
    elif is_late or not is_early or billable_out >= booking.check_out:
        # في الموعد أو بعده (أو Overstay / مغادرة بعد السماح): بدون تخفيض إقامة
        acc_actual = acc_booked
        projected_total = folio_total
        is_early = False if is_late else (is_early and billable_out < booking.check_out)
    else:
        denom = _accommodation_bill_nights_from_booking(
            booking, old_check_out=booking.check_out, old_acc=acc_booked
        )
        stayed_for_money = 1 if same_day_use else stayed_nights
        stayed_for_money = min(max(stayed_for_money, 0), denom)
        acc_actual = (acc_booked * Decimal(stayed_for_money) / Decimal(denom)).quantize(Q)
        projected_total = (acc_actual + svc_total + pos_total - discount).quantize(Q)

    projected_refund = max(Decimal("0"), (paid - projected_total).quantize(Q))
    projected_due = max(Decimal("0"), (projected_total - paid).quantize(Q))

    return DepartureSettlementPreview(
        check_in=booking.check_in,
        scheduled_check_out=scheduled_out,
        actual_departure=departure,
        booked_nights=booked_nights or bill_nights,
        stayed_nights=stayed_nights,
        cancelled_nights=cancelled_nights,
        accommodation_booked=acc_booked,
        accommodation_actual=acc_actual,
        accommodation_saved=(acc_booked - acc_actual).quantize(Q),
        services_total=svc_total,
        pos_total=pos_total,
        discount=discount,
        # الرسمي = نفس guest_account في الشريط / حساب الزبون / المحفظة المرتبطة بالحجز
        folio_total_booked=folio_total,
        folio_total_actual=folio_total,
        paid_amount=paid,
        refund_due=guest.amount_credit,
        balance_due=guest.amount_due,
        is_early_departure=bool(
            never_stayed
            or (is_early and departure < booking.check_out and not is_late)
        ),
        projected_folio_total=projected_total,
        projected_refund_due=projected_refund,
        projected_balance_due=projected_due,
    )


def _accommodation_bill_nights_from_booking(
    booking: HotelBooking,
    *,
    old_check_out: date,
    old_acc: Decimal,
) -> int:
    """عدد الليالي التي يُغطّيها accommodation_total — قد يختلف عن فترة التقويم."""
    stay_start = getattr(booking, "first_chargeable_night", None) or booking.check_in
    calendar_nights = max(0, (old_check_out - stay_start).days)
    if calendar_nights <= 0:
        return 1
    nightly = Decimal(str(booking.nightly_rate or 0)).quantize(Q)
    if nightly > 0 and old_acc > 0:
        priced_nights = int((old_acc / nightly).quantize(Q))
        if priced_nights < 1:
            priced_nights = 1
        if priced_nights < calendar_nights:
            return priced_nights
    return calendar_nights


def accommodation_after_early_departure(
    booking: HotelBooking,
    *,
    actual_departure: date,
    old_check_out: date,
    never_stayed: bool = False,
    db: Session | None = None,
    departure_at: datetime | None = None,
) -> Decimal:
    """تخفض الإقامة المخزّنة بنسبة الليالي — عند تقديم/تسجيل المغادرة.

    never_stayed=True: صفر إقامة (النزيل لم يسكن — استرداد كامل للعربون).
    إن وُجد db ولحظة مغادرة بعد السماح: تُحسب ليلة يوم المغادرة (لا تُلغى).
    """
    old_acc = Decimal(str(booking.accommodation_total or 0)).quantize(Q)
    if old_acc <= 0:
        return old_acc
    if never_stayed:
        return Decimal("0")
    billable_out = actual_departure
    if db is not None:
        billable_out = billable_departure_date(
            db, actual_departure, when=departure_at
        )
    stay_start = getattr(booking, "first_chargeable_night", None) or booking.check_in
    bill_nights = _accommodation_bill_nights_from_booking(
        booking, old_check_out=old_check_out, old_acc=old_acc
    )
    if bill_nights <= 0:
        return old_acc
    if billable_out <= stay_start:
        stayed = 1
    else:
        stayed = max(0, (billable_out - stay_start).days)
    stayed = min(max(stayed, 0), bill_nights)
    if stayed <= 0:
        stayed = 1 if old_acc > 0 else 0
    from modules.hotel.stay_rate_slices import trim_slices_to_nights

    trimmed = trim_slices_to_nights(booking, stayed)
    if trimmed is not None:
        return trimmed
    return (old_acc * Decimal(stayed) / Decimal(bill_nights)).quantize(Q)

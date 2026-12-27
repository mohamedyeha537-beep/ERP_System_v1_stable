"""تقرير حجوزات الفندق — استحقاق الإقامة مقابل التحصيل."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import (
    BookingPaymentStatus,
    BookingStatus,
    HotelBooking,
    RecordKind,
)


BOOKING_STATUS_LABELS: dict[str, str] = {
    BookingStatus.PENDING.value: "معلّق",
    BookingStatus.CONFIRMED.value: "مؤكّد",
    BookingStatus.CHECKED_IN.value: "مسكّن",
    BookingStatus.CHECKED_OUT.value: "مغادر",
    BookingStatus.CANCELLED.value: "ملغى",
    BookingStatus.NO_SHOW.value: "لم يحضر",
    BookingStatus.LATE_CANCELLATION.value: "إلغاء متأخر",
}

PAYMENT_STATUS_LABELS: dict[str, str] = {
    BookingPaymentStatus.UNPAID.value: "غير مدفوع",
    BookingPaymentStatus.PARTIALLY_PAID.value: "مدفوع جزئياً",
    BookingPaymentStatus.FULLY_PAID.value: "مدفوع بالكامل",
    BookingPaymentStatus.REFUNDED.value: "مُسترد",
}


@dataclass
class HotelBookingReportRow:
    booking_id: int
    reference: str
    guest_name: str
    check_in: date
    check_out: date
    nights: int
    booking_status: str
    booking_status_label: str
    payment_status: str
    payment_status_label: str
    accommodation_total: Decimal
    folio_total: Decimal
    paid_amount: Decimal
    balance: Decimal
    room_label: str = ""
    room_id: int | None = None
    paid_cash: Decimal = Decimal("0")
    paid_bank: Decimal = Decimal("0")
    paid_other: Decimal = Decimal("0")
    # قيمة الإقامة كاملة — للتسوية، وليست مبيعات الفترة
    stay_nights: int = 0
    stay_accommodation: Decimal = Decimal("0")
    stay_folio_total: Decimal = Decimal("0")


@dataclass
class HotelBookingsReportSummary:
    booking_count: int
    room_count: int
    nights_total: int
    accommodation_total: Decimal
    folio_total: Decimal
    paid_total: Decimal
    balance_total: Decimal
    checked_in_count: int
    checked_out_count: int
    arrivals_count: int = 0
    departures_count: int = 0
    # شقق/حجوزات مسدّدة بالكامل مقابل عليها متبقي
    paid_booking_count: int = 0
    paid_room_count: int = 0
    unpaid_booking_count: int = 0
    unpaid_room_count: int = 0
    # مخزون الشقق: إجمالي / مستأجر / متاح (للفترة)
    inventory_room_count: int = 0
    rented_room_count: int = 0
    free_room_count: int = 0
    # صافي مدفوع على حجوزات الفترة (فوليو — للجدول)
    paid_cash: Decimal = Decimal("0")
    paid_bank: Decimal = Decimal("0")
    paid_other: Decimal = Decimal("0")
    # حركة نقدية خلال الفترة المحددة (تحصيل / صرف)
    collected_cash: Decimal = Decimal("0")
    collected_bank: Decimal = Decimal("0")
    collected_other: Decimal = Decimal("0")
    collected_total: Decimal = Decimal("0")
    expenses_total: Decimal = Decimal("0")
    expenses_count: int = 0
    expense_cash: Decimal = Decimal("0")
    expense_bank: Decimal = Decimal("0")
    expense_other: Decimal = Decimal("0")
    consumables_total: Decimal = Decimal("0")
    consumables_count: int = 0
    consumable_cash: Decimal = Decimal("0")
    consumable_bank: Decimal = Decimal("0")
    consumable_other: Decimal = Decimal("0")
    purchases_other_total: Decimal = Decimal("0")
    purchases_other_count: int = 0
    purchases_other_cash: Decimal = Decimal("0")
    purchases_other_bank: Decimal = Decimal("0")
    purchases_other_other: Decimal = Decimal("0")
    refunds_total: Decimal = Decimal("0")
    refund_cash: Decimal = Decimal("0")
    refund_bank: Decimal = Decimal("0")
    refund_other: Decimal = Decimal("0")
    outflow_cash: Decimal = Decimal("0")
    outflow_bank: Decimal = Decimal("0")
    outflow_other: Decimal = Decimal("0")
    outflow_total: Decimal = Decimal("0")
    net_cash: Decimal = Decimal("0")
    net_bank: Decimal = Decimal("0")
    net_other: Decimal = Decimal("0")
    net_total: Decimal = Decimal("0")
    # ليالٍ سُجّل فيها أكثر من حجز على نفس الشقة داخل الفترة
    overlap_room_nights: int = 0
    overlap_booking_count: int = 0
    # ليالي إشغال فعلية (الشقة تُحسب مرة واحدة حتى مع التداخل)
    occupied_room_nights: int = 0


def _period_dates(start: datetime, end: datetime) -> tuple[date, date]:
    from modules.hotel.period_revenue import period_calendar_bounds

    return period_calendar_bounds(start, end)


def _booking_balance(db: Session, booking: HotelBooking) -> Decimal:
    from modules.hotel.folio import build_folio

    bal = build_folio(db, booking.id).balance
    return bal if bal > 0 else Decimal("0")


def _booking_to_row(db: Session, booking: HotelBooking) -> HotelBookingReportRow:
    from modules.hotel.folio import build_folio, build_payment_means_breakdown

    folio = build_folio(db, booking.id)
    acc = folio.accommodation
    folio_total = folio.total
    paid = folio.paid
    bal = folio.balance if folio.balance > 0 else Decimal("0")
    cash = bank = other = Decimal("0")
    try:
        means = build_payment_means_breakdown(db, booking)
        cash = Decimal(str(means.cash_net or 0)).quantize(Decimal("0.001"))
        bank = Decimal(str(means.bank_net or 0)).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        pass
    # المتبقي من مدفوع الفوليو = شركات / محفظة / تسوية بدون حركة كاش|مصرف
    paid_q = Decimal(str(paid or 0)).quantize(Decimal("0.001"))
    other = (paid_q - cash - bank).quantize(Decimal("0.001"))
    if other < 0:
        other = Decimal("0")
    nights = max((booking.check_out - booking.check_in).days, 0)
    bs = (
        booking.booking_status.value
        if hasattr(booking.booking_status, "value")
        else str(booking.booking_status)
    )
    ps = (
        booking.payment_status.value
        if hasattr(booking.payment_status, "value")
        else str(booking.payment_status)
    )
    room_label = ""
    room_id = int(booking.room_id) if booking.room_id else None
    if booking.room is not None:
        room_label = (
            booking.room.number or booking.room.name_ar or f"#{booking.room_id}"
        )
    return HotelBookingReportRow(
        booking_id=int(booking.id),
        reference=str(booking.reference or f"#{booking.id}"),
        guest_name=str(booking.guest_name or "—"),
        check_in=booking.check_in,
        check_out=booking.check_out,
        nights=nights,
        booking_status=bs,
        booking_status_label=BOOKING_STATUS_LABELS.get(bs, bs),
        payment_status=ps,
        payment_status_label=PAYMENT_STATUS_LABELS.get(ps, ps),
        accommodation_total=acc,
        folio_total=folio_total,
        paid_amount=paid,
        balance=bal,
        room_label=str(room_label or ""),
        room_id=room_id,
        paid_cash=cash,
        paid_bank=bank,
        paid_other=other,
    )


@dataclass
class HotelOpenBalancesSummary:
    booking_count: int
    balance_total: Decimal
    checked_in_count: int
    checked_in_balance: Decimal
    overdue_count: int
    overdue_balance: Decimal


def hotel_open_balances(db: Session) -> tuple[list[HotelBookingReportRow], HotelOpenBalancesSummary]:
    """حجوزات نشطة لها رصيد متبقٍ — لقطة SQL بدون build_folio لكل صف.

    الدقة الكاملة تبقى في صفحة تفاصيل الحجز / الفوليو. هذه القائمة للذمم والتنبيهات.
    """
    from modules.hotel.booking_debts import bookings_list_pay_summaries
    from modules.hotel.models import HotelRoom
    from sqlalchemy.orm import selectinload

    today = date.today()
    try:
        bookings = list(
            db.scalars(
                select(HotelBooking)
                .options(selectinload(HotelBooking.room))
                .where(
                    HotelBooking.record_kind != RecordKind.QUOTATION,
                    HotelBooking.booking_status.notin_(
                        (BookingStatus.CANCELLED, BookingStatus.NO_SHOW, BookingStatus.LATE_CANCELLATION)
                    ),
                    or_(
                        HotelBooking.booking_status == BookingStatus.CHECKED_IN,
                        HotelBooking.payment_status != BookingPaymentStatus.FULLY_PAID,
                    ),
                )
                .order_by(HotelBooking.check_in, HotelBooking.id)
                .limit(500)
            ).all()
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        bookings = list(
            db.scalars(
                select(HotelBooking)
                .options(selectinload(HotelBooking.room))
                .where(
                    HotelBooking.record_kind != RecordKind.QUOTATION,
                    HotelBooking.booking_status.notin_(
                        (BookingStatus.CANCELLED, BookingStatus.NO_SHOW, BookingStatus.LATE_CANCELLATION)
                    )
                )
                .order_by(HotelBooking.check_in, HotelBooking.id)
                .limit(500)
            ).all()
        )

    summaries = bookings_list_pay_summaries(db, [int(b.id) for b in bookings])
    filtered: list[tuple[HotelBooking, HotelBookingReportRow]] = []
    for b in bookings:
        pay = summaries.get(int(b.id)) or {}
        bal = Decimal(str(pay.get("due") or 0)).quantize(Decimal("0.001"))
        if bal <= Decimal("0.0005"):
            continue
        total = Decimal(str(pay.get("total") or 0)).quantize(Decimal("0.001"))
        paid = Decimal(str(pay.get("paid") or 0)).quantize(Decimal("0.001"))
        nights = max((b.check_out - b.check_in).days, 0)
        bs = b.booking_status.value if hasattr(b.booking_status, "value") else str(b.booking_status)
        ps = b.payment_status.value if hasattr(b.payment_status, "value") else str(b.payment_status)
        room_label = ""
        room_id = int(b.room_id) if b.room_id else None
        if b.room is not None:
            room_label = b.room.number or b.room.name_ar or f"#{b.room_id}"
        elif room_id:
            rm = db.get(HotelRoom, room_id)
            if rm is not None:
                room_label = rm.number or rm.name_ar or f"#{room_id}"
        acc = (
            Decimal(str(b.accommodation_total or 0))
            - Decimal(str(b.discount_amount or 0))
        ).quantize(Decimal("0.001"))
        row = HotelBookingReportRow(
            booking_id=int(b.id),
            reference=str(b.reference or f"#{b.id}"),
            guest_name=str(b.guest_name or "—"),
            check_in=b.check_in,
            check_out=b.check_out,
            nights=nights,
            booking_status=bs,
            booking_status_label=BOOKING_STATUS_LABELS.get(bs, bs),
            payment_status=ps,
            payment_status_label=PAYMENT_STATUS_LABELS.get(ps, ps),
            accommodation_total=acc,
            folio_total=total,
            paid_amount=paid,
            balance=bal,
            room_label=str(room_label or ""),
            room_id=room_id,
            paid_cash=Decimal("0"),
            paid_bank=Decimal("0"),
            paid_other=paid,
        )
        filtered.append((b, row))

    filtered.sort(key=lambda item: (item[1].balance, item[0].check_in), reverse=True)
    bookings_f = [b for b, _ in filtered]
    rows = [r for _, r in filtered]
    balance_total = Decimal("0")
    checked_in_count = 0
    checked_in_balance = Decimal("0")
    overdue_count = 0
    overdue_balance = Decimal("0")

    for b, row in zip(bookings_f, rows):
        balance_total += row.balance
        if b.booking_status == BookingStatus.CHECKED_IN:
            checked_in_count += 1
            checked_in_balance += row.balance
        elif b.check_out < today:
            overdue_count += 1
            overdue_balance += row.balance

    summary = HotelOpenBalancesSummary(
        booking_count=len(rows),
        balance_total=balance_total.quantize(Decimal("0.001")),
        checked_in_count=checked_in_count,
        checked_in_balance=checked_in_balance.quantize(Decimal("0.001")),
        overdue_count=overdue_count,
        overdue_balance=overdue_balance.quantize(Decimal("0.001")),
    )
    return rows, summary


def _period_hotel_outflows(
    db: Session, start: datetime, end: datetime
) -> tuple[Decimal, int, Decimal]:
    """مصروفات مجال الفندق + استردادات الحجوزات خلال الفترة."""
    flow = _period_cashflow_by_means(db, start, end)
    return flow["expenses_total"], flow["expenses_count"], flow["refunds_total"]


def _classify_pm_kind(db: Session, payment_method_id: int | None) -> str:
    if not payment_method_id:
        return "OTHER"
    try:
        from modules.payments.models import PaymentMethod, PaymentMethodKind
        from modules.payments.service import payment_method_kind_matches

        pm = db.get(PaymentMethod, int(payment_method_id))
        if pm is None:
            return "OTHER"
        if payment_method_kind_matches(pm, PaymentMethodKind.CASH):
            return "CASH"
        if payment_method_kind_matches(pm, PaymentMethodKind.BANK):
            return "BANK"
    except Exception:  # noqa: BLE001
        pass
    return "OTHER"


def _period_bounds(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    """حدود الفترة بتوقيت المحل — نفس منطق تحصيل الحجوزات (بدون تحويل UTC يُسقِط اليوم)."""
    from app.datetime_local import store_timezone

    tz = store_timezone()

    def _aware(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=tz)
        return dt.astimezone(tz)

    return _aware(start), _aware(end)


def _bucket() -> dict[str, Decimal]:
    z = Decimal("0")
    return {"CASH": z, "BANK": z, "OTHER": z}


def _add_amt(bucket: dict[str, Decimal], kind: str, amt: Decimal) -> None:
    key = kind if kind in ("CASH", "BANK") else "OTHER"
    bucket[key] += Decimal(str(amt or 0))


def _is_consumable_purchase(db: Session, purchase_id: int) -> bool:
    from modules.payments.models import PurchaseLine

    lines = list(
        db.scalars(
            select(PurchaseLine).where(PurchaseLine.purchase_id == int(purchase_id))
        ).all()
    )
    if not lines:
        return False
    for ln in lines:
        life = getattr(ln, "useful_life_months", None)
        if life not in (0, None):
            return False
        if getattr(ln, "product_id", None):
            return False
    return True


def _period_cashflow_by_means(db: Session, start: datetime, end: datetime) -> dict[str, Decimal | int]:
    """كل تحصيلات وصرف الفترة (تشغيل + مستهلكات + مشتريات + استرداد) حسب كاش/مصرف."""
    from sqlalchemy import func

    from modules.hotel.booking_models import (
        HotelBookingPayment,
        HotelBookingPaymentRefund,
    )
    from modules.payments.models import Purchase, PurchaseKind, PurchasePayment
    from modules.platform.business_domain import (
        BusinessDomain,
        purchase_domain_db_values,
    )

    s0, s1 = _period_bounds(start, end)

    collected = _bucket()
    expenses = _bucket()
    consumables = _bucket()
    purchases_other = _bucket()
    refunds = _bucket()

    for pmid, amt in db.execute(
        select(
            HotelBookingPayment.payment_method_id,
            func.coalesce(func.sum(HotelBookingPayment.amount), 0),
        )
        .where(
            HotelBookingPayment.created_at >= s0,
            HotelBookingPayment.created_at < s1,
        )
        .group_by(HotelBookingPayment.payment_method_id)
    ).all():
        _add_amt(collected, _classify_pm_kind(db, pmid), Decimal(str(amt or 0)))

    for r_pmid, p_pmid, amt in db.execute(
        select(
            HotelBookingPaymentRefund.payment_method_id,
            HotelBookingPayment.payment_method_id,
            HotelBookingPaymentRefund.amount,
        )
        .join(
            HotelBookingPayment,
            HotelBookingPayment.id == HotelBookingPaymentRefund.payment_id,
        )
        .where(
            HotelBookingPaymentRefund.created_at >= s0,
            HotelBookingPaymentRefund.created_at < s1,
        )
    ).all():
        _add_amt(
            refunds,
            _classify_pm_kind(db, r_pmid or p_pmid),
            Decimal(str(amt or 0)),
        )

    domain_vals = purchase_domain_db_values(BusinessDomain.HOTEL)
    pur_stmt = select(Purchase).where(
        Purchase.created_at >= s0,
        Purchase.created_at < s1,
    )
    if domain_vals is not None:
        pur_stmt = pur_stmt.where(Purchase.business_domain.in_(domain_vals))
    purchases = list(db.scalars(pur_stmt).all())

    expenses_count = 0
    consumables_count = 0
    purchases_other_count = 0

    for p in purchases:
        pid = int(p.id)
        amt = Decimal(str(p.amount or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        # فضّل تفصيل PurchasePayment إن وُجد، وإلا وسيلة الفاتورة
        pay_rows = list(
            db.execute(
                select(
                    PurchasePayment.payment_method_id,
                    func.coalesce(func.sum(PurchasePayment.amount), 0),
                )
                .where(PurchasePayment.purchase_id == pid)
                .group_by(PurchasePayment.payment_method_id)
            ).all()
        )
        splits: list[tuple[str, Decimal]] = []
        if pay_rows:
            for pmid, pamt in pay_rows:
                splits.append(
                    (_classify_pm_kind(db, pmid), Decimal(str(pamt or 0)))
                )
        else:
            splits.append((_classify_pm_kind(db, p.payment_method_id), amt))

        pkind = p.kind.value if hasattr(p.kind, "value") else str(p.kind or "")
        if pkind == PurchaseKind.EXPENSE.value:
            expenses_count += 1
            target = expenses
        elif pkind in (
            PurchaseKind.ASSET.value,
            PurchaseKind.INVENTORY.value,
        ) and _is_consumable_purchase(db, pid):
            consumables_count += 1
            target = consumables
        else:
            purchases_other_count += 1
            target = purchases_other

        for kind, pamt in splits:
            if pamt <= 0:
                continue
            _add_amt(target, kind, pamt)

    def q(v: Decimal) -> Decimal:
        return Decimal(str(v or 0)).quantize(Decimal("0.001"))

    def triple(b: dict[str, Decimal]) -> tuple[Decimal, Decimal, Decimal]:
        return q(b["CASH"]), q(b["BANK"]), q(b["OTHER"])

    collected_cash, collected_bank, collected_other = triple(collected)
    expense_cash, expense_bank, expense_other = triple(expenses)
    consumable_cash, consumable_bank, consumable_other = triple(consumables)
    po_cash, po_bank, po_other = triple(purchases_other)
    refund_cash, refund_bank, refund_other = triple(refunds)

    expenses_total = (expense_cash + expense_bank + expense_other).quantize(Decimal("0.001"))
    consumables_total = (consumable_cash + consumable_bank + consumable_other).quantize(
        Decimal("0.001")
    )
    purchases_other_total = (po_cash + po_bank + po_other).quantize(Decimal("0.001"))
    refunds_total = (refund_cash + refund_bank + refund_other).quantize(Decimal("0.001"))

    outflow_cash = (
        expense_cash + consumable_cash + po_cash + refund_cash
    ).quantize(Decimal("0.001"))
    outflow_bank = (
        expense_bank + consumable_bank + po_bank + refund_bank
    ).quantize(Decimal("0.001"))
    outflow_other = (
        expense_other + consumable_other + po_other + refund_other
    ).quantize(Decimal("0.001"))
    collected_total = (collected_cash + collected_bank + collected_other).quantize(
        Decimal("0.001")
    )
    outflow_total = (outflow_cash + outflow_bank + outflow_other).quantize(
        Decimal("0.001")
    )
    net_cash = (collected_cash - outflow_cash).quantize(Decimal("0.001"))
    net_bank = (collected_bank - outflow_bank).quantize(Decimal("0.001"))
    net_other = (collected_other - outflow_other).quantize(Decimal("0.001"))
    # الصافي = تحصيل الفترة − كل الصرف (لا يُستخدم مدفوع الفوليو هنا أبداً)
    net_total = (collected_total - outflow_total).quantize(Decimal("0.001"))

    return {
        "collected_cash": collected_cash,
        "collected_bank": collected_bank,
        "collected_other": collected_other,
        "collected_total": collected_total,
        "expenses_total": expenses_total,
        "expenses_count": expenses_count,
        "expense_cash": expense_cash,
        "expense_bank": expense_bank,
        "expense_other": expense_other,
        "consumables_total": consumables_total,
        "consumables_count": consumables_count,
        "consumable_cash": consumable_cash,
        "consumable_bank": consumable_bank,
        "consumable_other": consumable_other,
        "purchases_other_total": purchases_other_total,
        "purchases_other_count": purchases_other_count,
        "purchases_other_cash": po_cash,
        "purchases_other_bank": po_bank,
        "purchases_other_other": po_other,
        "refunds_total": refunds_total,
        "refund_cash": refund_cash,
        "refund_bank": refund_bank,
        "refund_other": refund_other,
        "outflow_cash": outflow_cash,
        "outflow_bank": outflow_bank,
        "outflow_other": outflow_other,
        "outflow_total": outflow_total,
        "net_cash": net_cash,
        "net_bank": net_bank,
        "net_other": net_other,
        "net_total": net_total,
    }


def first_hotel_booking_date(db: Session) -> date | None:
    """أقدم تاريخ حجز فعلي (وصول أو إنشاء) — بداية العمل على النظام."""
    from sqlalchemy import func

    row = db.execute(
        select(
            func.min(HotelBooking.check_in),
            func.min(HotelBooking.created_at),
        )
    ).one()
    candidates: list[date] = []
    check_in_min, created_min = row[0], row[1]
    if isinstance(check_in_min, datetime):
        candidates.append(check_in_min.date())
    elif isinstance(check_in_min, date):
        candidates.append(check_in_min)
    if isinstance(created_min, datetime):
        candidates.append(created_min.date())
    elif isinstance(created_min, date):
        candidates.append(created_min)
    return min(candidates) if candidates else None


def get_hotel_operations_start_date(db: Session) -> date | None:
    """متوافق للخلف — يعيد تاريخ أول حجز ولا يستبعد أي حركات."""
    return first_hotel_booking_date(db)


def apply_period_cashflow(
    summary: HotelBookingsReportSummary, flow: dict[str, Decimal | int]
) -> None:
    summary.collected_cash = flow["collected_cash"]  # type: ignore[assignment]
    summary.collected_bank = flow["collected_bank"]  # type: ignore[assignment]
    summary.collected_other = flow["collected_other"]  # type: ignore[assignment]
    summary.collected_total = flow["collected_total"]  # type: ignore[assignment]
    summary.expenses_total = flow["expenses_total"]  # type: ignore[assignment]
    summary.expenses_count = int(flow["expenses_count"])
    summary.expense_cash = flow["expense_cash"]  # type: ignore[assignment]
    summary.expense_bank = flow["expense_bank"]  # type: ignore[assignment]
    summary.expense_other = flow["expense_other"]  # type: ignore[assignment]
    summary.consumables_total = flow["consumables_total"]  # type: ignore[assignment]
    summary.consumables_count = int(flow["consumables_count"])
    summary.consumable_cash = flow["consumable_cash"]  # type: ignore[assignment]
    summary.consumable_bank = flow["consumable_bank"]  # type: ignore[assignment]
    summary.consumable_other = flow["consumable_other"]  # type: ignore[assignment]
    summary.purchases_other_total = flow["purchases_other_total"]  # type: ignore[assignment]
    summary.purchases_other_count = int(flow["purchases_other_count"])
    summary.purchases_other_cash = flow["purchases_other_cash"]  # type: ignore[assignment]
    summary.purchases_other_bank = flow["purchases_other_bank"]  # type: ignore[assignment]
    summary.purchases_other_other = flow["purchases_other_other"]  # type: ignore[assignment]
    summary.refunds_total = flow["refunds_total"]  # type: ignore[assignment]
    summary.refund_cash = flow["refund_cash"]  # type: ignore[assignment]
    summary.refund_bank = flow["refund_bank"]  # type: ignore[assignment]
    summary.refund_other = flow["refund_other"]  # type: ignore[assignment]
    summary.outflow_cash = flow["outflow_cash"]  # type: ignore[assignment]
    summary.outflow_bank = flow["outflow_bank"]  # type: ignore[assignment]
    summary.outflow_other = flow["outflow_other"]  # type: ignore[assignment]
    summary.outflow_total = flow["outflow_total"]  # type: ignore[assignment]
    summary.net_cash = flow["net_cash"]  # type: ignore[assignment]
    summary.net_bank = flow["net_bank"]  # type: ignore[assignment]
    summary.net_other = flow["net_other"]  # type: ignore[assignment]
    summary.net_total = flow["net_total"]  # type: ignore[assignment]


def empty_period_cashflow() -> dict[str, Decimal | int]:
    z = Decimal("0.000")
    return {
        "collected_cash": z,
        "collected_bank": z,
        "collected_other": z,
        "collected_total": z,
        "expenses_total": z,
        "expenses_count": 0,
        "expense_cash": z,
        "expense_bank": z,
        "expense_other": z,
        "consumables_total": z,
        "consumables_count": 0,
        "consumable_cash": z,
        "consumable_bank": z,
        "consumable_other": z,
        "purchases_other_total": z,
        "purchases_other_count": 0,
        "purchases_other_cash": z,
        "purchases_other_bank": z,
        "purchases_other_other": z,
        "refunds_total": z,
        "refund_cash": z,
        "refund_bank": z,
        "refund_other": z,
        "outflow_cash": z,
        "outflow_bank": z,
        "outflow_other": z,
        "outflow_total": z,
        "net_cash": z,
        "net_bank": z,
        "net_other": z,
        "net_total": z,
    }


def hotel_bookings_in_period(
    db: Session,
    start: datetime,
    end: datetime,
    *,
    cashflow_start: datetime | None = None,
    cashflow_end: datetime | None = None,
) -> tuple[list[HotelBookingReportRow], HotelBookingsReportSummary]:
    """حجوزات تتقاطع مع الفترة (check_in < end و check_out > start).

    المبيعات والليالي = استحقاق داخل الفترة فقط (ليالي الإقامة الواقعة فيها
    + خدمات ومطعم الفوليو المنسوبة لتلك الفترة). مدفوع الصف ومتبقيه يبقيان
    تسوية الإقامة كاملة. ليوم واحد: الشقق المؤجّرة التي تغطي ذلك اليوم.
    """
    from modules.hotel.folio import build_folio
    from modules.hotel.period_revenue import overlap_room_nights, period_stay_value

    s_date, e_date = _period_dates(start, end)
    bookings = list(
        db.scalars(
            select(HotelBooking)
            .where(
                HotelBooking.check_in < e_date,
                # >= حتى تدخل إقامة نفس اليوم، وحجز يغادر صباح أول يوم وفي يوم المغادرة خدمة
                HotelBooking.check_out >= s_date,
                HotelBooking.record_kind != RecordKind.QUOTATION,
                HotelBooking.booking_status.notin_(
                    (BookingStatus.CANCELLED, BookingStatus.NO_SHOW, BookingStatus.LATE_CANCELLATION)
                ),
            )
            .order_by(HotelBooking.check_in, HotelBooking.id)
        ).all()
    )

    rows: list[HotelBookingReportRow] = []
    acc_total = Decimal("0")
    folio_total = Decimal("0")
    paid_total = Decimal("0")
    paid_cash = Decimal("0")
    paid_bank = Decimal("0")
    paid_other = Decimal("0")
    balance_total = Decimal("0")
    nights_total = 0
    checked_in = 0
    checked_out = 0
    arrivals = 0
    departures = 0
    room_ids: set[int] = set()
    unpaid_room_ids: set[int] = set()
    paid_booking_count = 0
    unpaid_booking_count = 0
    night_claims: list[tuple[int, int, date]] = []

    for b in bookings:
        row = _booking_to_row(db, b)
        folio = build_folio(db, b.id)
        value = period_stay_value(db, b, folio, s_date, e_date)
        if value.nights <= 0 and value.extras <= 0:
            continue
        row.stay_nights = int(b.nights or 0)
        row.stay_accommodation = Decimal(str(folio.accommodation or 0)).quantize(Decimal("0.001"))
        row.stay_folio_total = Decimal(str(folio.total or 0)).quantize(Decimal("0.001"))
        row.nights = value.nights
        row.accommodation_total = value.accommodation
        row.folio_total = value.sales
        if b.booking_status == BookingStatus.CHECKED_IN:
            checked_in += 1
        if b.booking_status == BookingStatus.CHECKED_OUT:
            checked_out += 1
        if s_date <= b.check_in < e_date:
            arrivals += 1
        if s_date < b.check_out <= e_date:
            departures += 1
        if row.room_id:
            room_ids.add(row.room_id)
            for night in value.night_dates:
                night_claims.append((row.booking_id, row.room_id, night))
        if row.balance > Decimal("0.0005"):
            unpaid_booking_count += 1
            if row.room_id:
                unpaid_room_ids.add(row.room_id)
        else:
            paid_booking_count += 1
        acc_total += row.accommodation_total
        folio_total += row.folio_total
        paid_total += row.paid_amount
        paid_cash += row.paid_cash
        paid_bank += row.paid_bank
        balance_total += row.balance
        nights_total += row.nights
        rows.append(row)

    overlap_nights, overlap_bookings = overlap_room_nights(night_claims)
    from modules.hotel.models import HotelRoom
    from modules.hotel.occupancy_rate import unique_occupied_room_nights

    inventory_ids = {
        int(rid)
        for rid in db.scalars(
            select(HotelRoom.id).where(HotelRoom.is_active.is_(True))
        ).all()
    }
    if not inventory_ids:
        inventory_ids = {int(rid) for rid in db.scalars(select(HotelRoom.id)).all()}
    occupied_nights = unique_occupied_room_nights(
        night_claims, inventory_room_ids=inventory_ids
    )

    # «أخرى» = مدفوع الفوليو − كاش − مصرف (شركات/تسوية/محفظة). لا نجمع paid_other صفاً
    # لأن بعض الحجوزات فيها دفعات كاش/مصرف أعلى من رصيد الفوليو (زيادة/مرتجع).
    paid_other = (paid_total - paid_cash - paid_bank).quantize(Decimal("0.001"))
    if paid_other < 0:
        paid_other = Decimal("0")

    flow_s = cashflow_start if cashflow_start is not None else start
    flow_e = cashflow_end if cashflow_end is not None else end
    if flow_s >= flow_e:
        flow = empty_period_cashflow()
    else:
        flow = _period_cashflow_by_means(db, flow_s, flow_e)

    room_count = len(room_ids) if room_ids else len(rows)
    from sqlalchemy import func

    from modules.hotel.models import HotelRoom

    inventory_room_count = int(
        db.scalar(
            select(func.count())
            .select_from(HotelRoom)
            .where(HotelRoom.is_active.is_(True))
        )
        or 0
    )
    # إن فشل فلتر is_active لأي سبب، لا تُظهر صفراً مضللاً
    if inventory_room_count <= 0:
        inventory_room_count = int(
            db.scalar(select(func.count()).select_from(HotelRoom)) or 0
        )
    rented_room_count = int(room_count)
    free_room_count = max(0, inventory_room_count - rented_room_count)
    # الشقة المسدّدة هي التي لا يبقى على أي حجز لها في الفترة رصيد.
    # الشقة التي فيها حجز مسدّد وآخر عليه متبقي تُحسب مرة واحدة ضمن الباقي.
    if room_ids:
        paid_rooms_n = len(room_ids - unpaid_room_ids)
        unpaid_rooms_n = len(unpaid_room_ids & room_ids)
    else:
        paid_rooms_n = paid_booking_count
        unpaid_rooms_n = unpaid_booking_count
    summary = HotelBookingsReportSummary(
        booking_count=len(rows),
        room_count=room_count,
        nights_total=nights_total,
        accommodation_total=acc_total.quantize(Decimal("0.001")),
        folio_total=folio_total.quantize(Decimal("0.001")),
        paid_total=paid_total.quantize(Decimal("0.001")),
        balance_total=balance_total.quantize(Decimal("0.001")),
        checked_in_count=checked_in,
        checked_out_count=checked_out,
        arrivals_count=arrivals,
        departures_count=departures,
        paid_booking_count=paid_booking_count,
        paid_room_count=paid_rooms_n,
        unpaid_booking_count=unpaid_booking_count,
        unpaid_room_count=unpaid_rooms_n,
        inventory_room_count=inventory_room_count,
        rented_room_count=rented_room_count,
        free_room_count=free_room_count,
        paid_cash=paid_cash.quantize(Decimal("0.001")),
        paid_bank=paid_bank.quantize(Decimal("0.001")),
        paid_other=paid_other.quantize(Decimal("0.001")),
        overlap_room_nights=overlap_nights,
        overlap_booking_count=overlap_bookings,
        occupied_room_nights=occupied_nights,
    )
    apply_period_cashflow(summary, flow)
    return rows, summary

"""مستحقات حجوزات الفندق — ترحيل عند المغادرة، تحصيل (كامل/جزئي)، ملاحظات وتذكير."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, noload

from modules.hotel.booking_models import (
    HotelBooking,
    HotelBookingDebt,
    HotelBookingDebtStatus,
)
from modules.hotel.booking_service import BookingError, log_audit, record_payment


def debt_remaining(debt: HotelBookingDebt) -> Decimal:
    if debt.amount_remaining is not None:
        return Decimal(str(debt.amount_remaining)).quantize(Decimal("0.001"))
    return Decimal(str(debt.amount or 0)).quantize(Decimal("0.001"))


def list_open_debts(db: Session, *, booking_id: int | None = None) -> list[HotelBookingDebt]:
    stmt = (
        select(HotelBookingDebt)
        .options(
            joinedload(HotelBookingDebt.booking).options(
                noload(HotelBooking.room),
                noload(HotelBooking.room_type),
                noload(HotelBooking.guests),
                noload(HotelBooking.services),
                noload(HotelBooking.payments),
                noload(HotelBooking.debts),
                noload(HotelBooking.room_assignments),
            ),
            noload(HotelBookingDebt.collection_payment),
        )
        .where(HotelBookingDebt.status == HotelBookingDebtStatus.OPEN)
    )
    if booking_id is not None:
        stmt = stmt.where(HotelBookingDebt.booking_id == booking_id)
    return list(db.scalars(stmt.order_by(HotelBookingDebt.id.desc())).unique().all())


def debt_reminder_date(debt: HotelBookingDebt) -> date | None:
    rem = getattr(debt, "reminder_at", None)
    if rem is None:
        return None
    if isinstance(rem, datetime):
        return rem.date()
    return rem


def normalize_reminder_time(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    parts = text.replace(".", ":").split(":")
    try:
        hh = max(0, min(23, int(parts[0])))
        mm = max(0, min(59, int(parts[1]))) if len(parts) > 1 else 0
        return f"{hh:02d}:{mm:02d}"
    except (TypeError, ValueError):
        return None


def debt_reminder_time_str(debt: HotelBookingDebt) -> str | None:
    return normalize_reminder_time(getattr(debt, "reminder_time", None))


def debt_reminder_is_due(
    debt: HotelBookingDebt, *, as_of: date | datetime | None = None
) -> bool:
    """حان موعد التذكير (تاريخ + وقت اختياري) أو بلا موعد = كل وردية."""
    from app.datetime_local import now_local

    if as_of is None:
        now = now_local()
    elif isinstance(as_of, datetime):
        now = as_of
    else:
        # مقارنة تاريخ فقط — بدون وقت
        rem_d = debt_reminder_date(debt)
        if rem_d is None:
            return True
        return rem_d <= as_of

    rem_d = debt_reminder_date(debt)
    if rem_d is None:
        return True
    today = now.date() if hasattr(now, "date") else now
    if rem_d < today:
        return True
    if rem_d > today:
        return False
    t_s = debt_reminder_time_str(debt)
    if not t_s:
        return True
    try:
        hh, mm = (int(x) for x in t_s.split(":", 1))
        now_mins = now.hour * 60 + now.minute
        return now_mins >= hh * 60 + mm
    except (TypeError, ValueError):
        return True


def list_debts_due_for_shift_followup(db: Session, *, as_of: date | None = None) -> list[HotelBookingDebt]:
    """مستحقات مفتوحة حان موعد تذكيرها، أو بلا موعد (تذكير كل وردية)."""
    from app.datetime_local import now_local

    now = now_local() if as_of is None else as_of
    rows = list_open_debts(db)
    out: list[HotelBookingDebt] = []
    for d in rows:
        if debt_remaining(d) <= Decimal("0.0005"):
            continue
        if debt_reminder_is_due(d, as_of=now):
            out.append(d)
    return out


def list_booking_debts(db: Session, booking_id: int) -> list[HotelBookingDebt]:
    return list(
        db.scalars(
            select(HotelBookingDebt)
            .where(HotelBookingDebt.booking_id == booking_id)
            .order_by(HotelBookingDebt.id.desc())
        ).all()
    )


def sync_open_debts_with_folio(
    db: Session,
    booking_id: int,
    *,
    user_id: int | None = None,
) -> int:
    """يحدّث مستحقات المغادرة المفتوحة لتطابق متبقي الفوليو بعد سداد/فصل وجبات."""
    from modules.hotel.folio import build_folio, clear_folio_cache

    try:
        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    try:
        folio_due = max(Decimal("0"), Decimal(str(build_folio(db, int(booking_id)).balance or 0)))
    except Exception:  # noqa: BLE001
        return 0
    folio_due = folio_due.quantize(Decimal("0.001"))
    changed = 0
    for debt in list_open_debts(db, booking_id=int(booking_id)):
        rem = debt_remaining(debt)
        if folio_due <= Decimal("0.0005"):
            debt.amount_remaining = Decimal("0")
            debt.status = HotelBookingDebtStatus.COLLECTED
            debt.collected_at = datetime.now(timezone.utc)
            if user_id is not None:
                debt.collected_by_id = user_id
            log_audit(
                db,
                entity_type="booking_debt",
                entity_id=debt.id,
                action="collect",
                new_value=str(rem),
                reason="تصفير تلقائي بعد سداد أو فصل فواتير من الحجز",
                user_id=user_id,
            )
            changed += 1
        elif abs(rem - folio_due) > Decimal("0.0005"):
            # طابق الدين مع الفوليو صعوداً أو هبوطاً (فصل وجبات يقلّل المتبقي)
            debt.amount_remaining = folio_due
            if folio_due < rem:
                log_audit(
                    db,
                    entity_type="booking_debt",
                    entity_id=debt.id,
                    action="collect",
                    new_value=str((rem - folio_due).quantize(Decimal("0.001"))),
                    reason=f"تخفيض المستحق ليطابق الفوليو — متبقي {folio_due}",
                    user_id=user_id,
                )
            else:
                log_audit(
                    db,
                    entity_type="booking_debt",
                    entity_id=debt.id,
                    action="update",
                    old_value=str(rem),
                    new_value=str(folio_due),
                    reason=f"مواءمة المستحق مع الفوليو — متبقي {folio_due}",
                    user_id=user_id,
                )
            changed += 1
    if changed:
        try:
            from modules.hotel.nav_badges import invalidate_hotel_nav_badges

            invalidate_hotel_nav_badges()
        except Exception:
            pass
        db.flush()
    return changed


def create_checkout_debt(
    db: Session,
    booking: HotelBooking,
    amount: Decimal,
    *,
    user_id: int | None = None,
    note: str | None = None,
    settlement_json: str | None = None,
    reminder_at: date | None = None,
    reminder_time: str | None = None,
) -> HotelBookingDebt:
    amt = Decimal(str(amount)).quantize(Decimal("0.001"))
    if amt <= 0:
        raise BookingError("مبلغ المستحق غير صالح.")
    # حد ائتمان الشركة يُفرض عند إنشاء حجز جديد — لا يُحبس النزيل في الشقة
    # عند المغادرة: يُرحَّل المتبقي إلى الذمم لتحرير الشقة والتحصيل لاحقاً.
    # إن وُجد مستحق مفتوح (مثلاً من تسجيل الشركة عند الإنشاء) نحدّثه بدل رفض المغادرة.
    existing = db.scalar(
        select(HotelBookingDebt).where(
            HotelBookingDebt.booking_id == booking.id,
            HotelBookingDebt.status == HotelBookingDebtStatus.OPEN,
        )
    )
    if existing is not None:
        old_rem = debt_remaining(existing)
        old_amt = Decimal(str(existing.amount or 0)).quantize(Decimal("0.001"))
        if amt > old_amt:
            existing.amount = amt
        existing.amount_remaining = amt
        note_clean = (note or "").strip()
        if note_clean:
            existing.reason = note_clean
        if settlement_json:
            existing.settlement_json = settlement_json
        if reminder_at is not None:
            existing.reminder_at = reminder_at
            existing.reminder_time = (
                normalize_reminder_time(reminder_time) if reminder_at else None
            )
        db.flush()
        try:
            from modules.hotel.nav_badges import invalidate_hotel_nav_badges

            invalidate_hotel_nav_badges()
        except Exception:
            pass
        if abs(old_rem - amt) > Decimal("0.0005"):
            log_audit(
                db,
                entity_type="booking_debt",
                entity_id=existing.id,
                action="update",
                old_value=str(old_rem),
                new_value=str(amt),
                reason=existing.reason or "مواءمة المستحق المفتوح مع متبقي المغادرة",
                user_id=user_id,
            )
        return existing
    debt = HotelBookingDebt(
        booking_id=booking.id,
        amount=amt,
        amount_remaining=amt,
        status=HotelBookingDebtStatus.OPEN,
        reason=(note or "").strip() or "دين عند المغادرة — لم يتم التسديد",
        reminder_at=reminder_at,
        reminder_time=normalize_reminder_time(reminder_time) if reminder_at else None,
        settlement_json=settlement_json,
        created_by_id=user_id,
    )
    db.add(debt)
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:
        pass
    log_audit(
        db,
        entity_type="booking_debt",
        entity_id=debt.id,
        action="create",
        new_value=str(amt),
        reason=debt.reason,
        user_id=user_id,
    )
    return debt


def collect_booking_debt(
    db: Session,
    debt_id: int,
    *,
    payment_method_id: int,
    user_id: int | None = None,
    note: str | None = None,
    amount: Decimal | None = None,
) -> HotelBookingDebt:
    debt = db.get(HotelBookingDebt, debt_id)
    if debt is None:
        raise BookingError("سجل المستحق غير موجود.")
    if debt.status != HotelBookingDebtStatus.OPEN:
        raise BookingError("هذا المستحق ليس مفتوحاً.")
    remaining = debt_remaining(debt)
    if remaining <= Decimal("0.0005"):
        raise BookingError("لا يتبقى مبلغ على هذا المستحق.")
    try:
        take = (
            Decimal(str(amount)).quantize(Decimal("0.001"))
            if amount is not None
            else remaining
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BookingError("مبلغ التحصيل غير صالح.") from exc
    if take <= Decimal("0.0005"):
        raise BookingError("أدخل مبلغ تحصيل أكبر من صفر.")
    if take > remaining + Decimal("0.0005"):
        raise BookingError(f"المبلغ أكبر من المتبقي ({remaining} د.ل).")

    pay = record_payment(
        db,
        debt.booking_id,
        amount=take,
        payment_method_id=payment_method_id,
        is_deposit=False,
        user_id=user_id,
        note=(note or "").strip()
        or f"تحصيل مستحق حجز #{debt.booking_id} ({take} من {remaining})",
        allow_closed=True,
    )
    new_rem = (remaining - take).quantize(Decimal("0.001"))
    if new_rem < 0:
        new_rem = Decimal("0")
    debt.amount_remaining = new_rem
    if new_rem <= Decimal("0.0005"):
        debt.amount_remaining = Decimal("0")
        debt.status = HotelBookingDebtStatus.COLLECTED
        debt.collected_at = datetime.now(timezone.utc)
        debt.collected_by_id = user_id
        debt.collection_payment_id = pay.id
    log_audit(
        db,
        entity_type="booking_debt",
        entity_id=debt.id,
        action="collect",
        new_value=str(take),
        reason=f"متبقي بعد التحصيل: {debt.amount_remaining}",
        user_id=user_id,
    )
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:
        pass
    return debt


def update_debt_followup(
    db: Session,
    debt_id: int,
    *,
    note: str | None = None,
    reminder_at: date | None = None,
    reminder_time: str | None = None,
    clear_reminder: bool = False,
    user_id: int | None = None,
) -> HotelBookingDebt:
    debt = db.get(HotelBookingDebt, debt_id)
    if debt is None:
        raise BookingError("سجل المستحق غير موجود.")
    if debt.status != HotelBookingDebtStatus.OPEN:
        raise BookingError("يمكن تحديث المستحقات المفتوحة فقط.")
    note_s = (note or "").strip()
    if note_s:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        line = f"[{stamp}] {note_s}"
        prev = (debt.follow_up_notes or "").strip()
        debt.follow_up_notes = f"{prev}\n{line}".strip() if prev else line
    if clear_reminder:
        debt.reminder_at = None
        debt.reminder_time = None
    elif reminder_at is not None:
        debt.reminder_at = reminder_at
        debt.reminder_time = normalize_reminder_time(reminder_time)
    log_audit(
        db,
        entity_type="booking_debt",
        entity_id=debt.id,
        action="followup",
        new_value=(
            f"{debt.reminder_at or ''}"
            + (f" {debt.reminder_time}" if debt.reminder_time else "")
        ).strip(),
        reason=note_s or None,
        user_id=user_id,
    )
    db.flush()
    return debt


def write_off_booking_debt(
    db: Session,
    debt_id: int,
    *,
    reason: str | None,
    user_id: int | None = None,
) -> HotelBookingDebt:
    debt = db.get(HotelBookingDebt, debt_id)
    if debt is None:
        raise BookingError("سجل المستحق غير موجود.")
    if debt.status != HotelBookingDebtStatus.OPEN:
        raise BookingError("يمكن شطب المستحقات المفتوحة فقط.")
    why = (reason or "").strip() or "شطب مستحق — عدم التسديد (خسارة)"
    debt.status = HotelBookingDebtStatus.WRITTEN_OFF
    debt.written_off_at = datetime.now(timezone.utc)
    debt.written_off_by_id = user_id
    debt.write_off_reason = why
    debt.amount_remaining = Decimal("0")
    log_audit(
        db,
        entity_type="booking_debt",
        entity_id=debt.id,
        action="write_off",
        new_value=str(debt.amount),
        reason=why,
        user_id=user_id,
    )
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:
        pass
    return debt


def _apply_false_debt_folio_credit(
    db: Session,
    booking_id: int,
    *,
    amount: Decimal,
    user_id: int | None,
    reason: str,
) -> None:
    """يصفّر متبقي الفوليو ببند تصحيحي سالب — بدون قبض نقدي وبدون مصروف خسارة."""
    from modules.hotel.booking_models import HotelBookingService
    from modules.hotel.folio import booking_balance_due, clear_folio_cache

    due = Decimal(str(booking_balance_due(db, int(booking_id)) or 0)).quantize(
        Decimal("0.001")
    )
    credit = min(due, Decimal(str(amount or 0)).quantize(Decimal("0.001")))
    if credit <= Decimal("0.0005"):
        return
    neg = (-credit).quantize(Decimal("0.001"))
    svc = HotelBookingService(
        booking_id=int(booking_id),
        name_ar="تصحيح مديونية وهمية (خطأ تشغيلي)",
        quantity=Decimal("1"),
        unit_price=neg,
        line_total=neg,
        notes=(reason or "")[:400] or None,
        added_by_id=user_id,
        charged_to_guest=True,
        service_code="DEBT_CORRECTION",
        folio_side="GUEST",
        company_amount=Decimal("0"),
        guest_amount=neg,
    )
    db.add(svc)
    db.flush()
    try:
        clear_folio_cache(db)
    except Exception:
        pass
    from modules.hotel.booking_service import _recalc_payment_status

    booking = db.get(HotelBooking, int(booking_id))
    if booking is not None:
        _recalc_payment_status(db, booking)


def correct_false_booking_debt(
    db: Session,
    debt_id: int,
    *,
    reason: str | None,
    user_id: int | None = None,
) -> HotelBookingDebt:
    """إعفاء مديونية وهمية (نسيت إقفال الحجز…) دون تسجيل خسارة على الربح.

    يغلق سجل الذمم ويضيف بنداً تصحيحياً على الفوليو ليختفي المتبقي من المطالبات.
    """
    debt = db.get(HotelBookingDebt, debt_id)
    if debt is None:
        raise BookingError("سجل المستحق غير موجود.")
    if debt.status != HotelBookingDebtStatus.OPEN:
        raise BookingError("يمكن تصحيح المستحقات المفتوحة فقط.")
    why = (reason or "").strip()
    if len(why) < 4:
        raise BookingError("اكتب سبب التصحيح (مثال: النزيل غادر ولا دين — خطأ عدم الإقفال).")

    rem = debt_remaining(debt)
    _apply_false_debt_folio_credit(
        db,
        int(debt.booking_id),
        amount=rem if rem > 0 else Decimal(str(debt.amount or 0)),
        user_id=user_id,
        reason=why,
    )

    debt.status = HotelBookingDebtStatus.CORRECTED
    debt.written_off_at = datetime.now(timezone.utc)
    debt.written_off_by_id = user_id
    debt.write_off_reason = f"تصحيح بدون خسارة: {why}"
    debt.amount_remaining = Decimal("0")
    log_audit(
        db,
        entity_type="booking_debt",
        entity_id=debt.id,
        action="debt_corrected",
        new_value=str(debt.amount),
        reason=why,
        user_id=user_id,
    )
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:
        pass
    return debt


def correct_false_booking_balance(
    db: Session,
    booking_id: int,
    *,
    reason: str | None,
    user_id: int | None = None,
) -> Decimal:
    """تصحيح متبقي فوليو بلا سجل ذمم (مغادر/مقيم يظهر في الذمم بالخطأ)."""
    from modules.hotel.folio import booking_balance_due

    why = (reason or "").strip()
    if len(why) < 4:
        raise BookingError("اكتب سبب التصحيح.")
    booking = db.get(HotelBooking, int(booking_id))
    if booking is None:
        raise BookingError("الحجز غير موجود.")
    due = Decimal(str(booking_balance_due(db, int(booking_id)) or 0)).quantize(
        Decimal("0.001")
    )
    if due <= Decimal("0.0005"):
        raise BookingError("لا يوجد متبقٍ للتصحيح على هذا الحجز.")
    _apply_false_debt_folio_credit(
        db, int(booking_id), amount=due, user_id=user_id, reason=why
    )
    # أغلق أي ذمم مفتوحة مرتبطة
    for d in list_open_debts(db, booking_id=int(booking_id)):
        if d.status == HotelBookingDebtStatus.OPEN:
            d.status = HotelBookingDebtStatus.CORRECTED
            d.written_off_at = datetime.now(timezone.utc)
            d.written_off_by_id = user_id
            d.write_off_reason = f"تصحيح بدون خسارة: {why}"
            d.amount_remaining = Decimal("0")
    log_audit(
        db,
        entity_type="booking",
        entity_id=int(booking_id),
        action="debt_balance_corrected",
        new_value=str(due),
        reason=why,
        user_id=user_id,
    )
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:
        pass
    return due


def create_uncollectible_checkout_debt(
    db: Session,
    booking: HotelBooking,
    amount: Decimal,
    *,
    user_id: int | None = None,
    note: str | None = None,
    settlement_json: str | None = None,
) -> HotelBookingDebt:
    """دين مغادرة مسجّل فوراً كـ«غير قابل للتحصيل» (شطب/خسارة) — للأدمن فقط."""
    why = (note or "").strip() or "مستحق غير قابل للتحصيل عند المغادرة (قرار إداري)"
    debt = create_checkout_debt(
        db,
        booking,
        amount,
        user_id=user_id,
        note=why,
        settlement_json=settlement_json,
        reminder_at=None,
    )
    return write_off_booking_debt(
        db,
        int(debt.id),
        reason=why,
        user_id=user_id,
    )


def open_debts_summary(db: Session) -> tuple[list[HotelBookingDebt], Decimal]:
    """مستحقات مفتوحة لها متبقٍ مسجّل — بدون بناء فوليو لكل صف (قائمة/شارات).

    مزامنة الفوليو ↔ السجل تتم في مسارات الكتابة أو سكربت الصيانة.
    """
    rows: list[HotelBookingDebt] = []
    total = Decimal("0")
    for r in list_open_debts(db):
        rem = debt_remaining(r)
        if rem <= Decimal("0.0005"):
            continue
        rows.append(r)
        total += rem
    return rows, total.quantize(Decimal("0.001"))


def debts_followup_counts(db: Session) -> dict[str, int]:
    due = list_debts_due_for_shift_followup(db)
    open_rows, _ = open_debts_summary(db)
    return {
        "open": len(open_rows),
        "due_today": len(due),
        "no_reminder": sum(1 for d in due if d.reminder_at is None),
    }


def cleanup_stale_debt_alerts(db: Session) -> int:
    """يصفر مستحقات مفتوحة بلا متبقٍ ويوقف تتبّع المطالبة بعد السداد — يمنع شارة وهمية."""
    from modules.hotel.follow_up import clear_claim_wa_if_settled

    changed = 0
    # أولاً: طابق مستحقات المغادرة المفتوحة مع رصيد الفوليو (سداد عبر القبض دون collect_debt)
    booking_ids = {int(d.booking_id) for d in list_open_debts(db)}
    for bid in booking_ids:
        try:
            changed += int(sync_open_debts_with_folio(db, bid) or 0)
        except Exception:  # noqa: BLE001
            continue

    now = datetime.now(timezone.utc)
    for debt in list_open_debts(db):
        if debt_remaining(debt) > Decimal("0.0005"):
            continue
        debt.amount_remaining = Decimal("0")
        debt.status = HotelBookingDebtStatus.COLLECTED
        debt.collected_at = now
        changed += 1

    try:
        watched = list(
            db.scalars(
                select(HotelBooking).where(HotelBooking.claim_wa_until_paid.is_(True))
            ).all()
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        watched = []
    for booking in watched:
        try:
            if clear_claim_wa_if_settled(db, booking):
                changed += 1
        except Exception:  # noqa: BLE001
            continue

    if changed:
        try:
            from modules.hotel.nav_badges import invalidate_hotel_nav_badges

            invalidate_hotel_nav_badges()
        except Exception:
            pass
        db.flush()
    return changed


def debts_nav_badge_count(db: Session) -> int:
    """عدد حجوزات عليها مستحق مفتوح مسجّل — استعلام واحد خفيف للشارة.

    لا يعيد بناء الفوليو لكل حجز (ذلك كان يجمّد كل صفحات الفندق/الخزينة).
    تنظيف السجلات الوهمية يتم عبر cleanup_stale_debt_alerts في مسارات الكتابة/الصيانة.
    """
    rem = func.coalesce(HotelBookingDebt.amount_remaining, HotelBookingDebt.amount)
    n = db.scalar(
        select(func.count(func.distinct(HotelBookingDebt.booking_id))).where(
            HotelBookingDebt.status == HotelBookingDebtStatus.OPEN,
            rem > Decimal("0.0005"),
        )
    )
    return int(n or 0)


def bookings_with_debt_amounts(
    db: Session, booking_ids: list[int]
) -> dict[int, Decimal]:
    """معرّف الحجز → المتبقي الإجمالي (>0) لعرض شارة المستحق في قائمة الحجوزات.

    إن وُجد مستحق مفتوح مُواءَم مع الفوليو يُعرض هو (نفس رقم الفاتورة)،
    وإلا تقدير الإقامة + قيود الغرفة المفتوحة.
    """
    summaries = bookings_list_pay_summaries(db, booking_ids)
    return {
        bid: row["due"]
        for bid, row in summaries.items()
        if row.get("due", Decimal("0")) > Decimal("0.0005")
    }


def bookings_list_pay_summaries(
    db: Session, booking_ids: list[int]
) -> dict[int, dict[str, Decimal]]:
    """ملخص قائمة الحجوزات من الفوليو: إقامة + مطعم + مغسلة − المدفوع.

    إن تطابق المدفوع مع المستحق فالحالة مدفوعة. المستحق يظهر فقط إذا بقي مبلغ
    بعد المدفوع. رصيد المحفظة لا يُعرض للصرف ما دام على الطرف حجز مستحق.
    """
    if not booking_ids:
        return {}
    from modules.customers.models import Customer
    from modules.hotel.booking_models import BookingStatus, RecordKind
    from modules.hotel.models import RoomCharge
    from sqlalchemy import func

    out: dict[int, dict[str, Decimal]] = {}
    id_list = [int(i) for i in booking_ids]
    id_set = set(id_list)

    recorded_debt: dict[int, Decimal] = {}
    rem_expr = func.coalesce(HotelBookingDebt.amount_remaining, HotelBookingDebt.amount)
    for bid, amt in db.execute(
        select(HotelBookingDebt.booking_id, func.coalesce(func.sum(rem_expr), 0))
        .where(
            HotelBookingDebt.booking_id.in_(id_list),
            HotelBookingDebt.status == HotelBookingDebtStatus.OPEN,
        )
        .group_by(HotelBookingDebt.booking_id)
    ).all():
        if bid is None:
            continue
        val = Decimal(str(amt or 0)).quantize(Decimal("0.001"))
        if val > Decimal("0.0005"):
            recorded_debt[int(bid)] = val

    # مستحقات الشقة المفتوحة (نزيل + شركة) — بدون بناء فوليو لكل حجز
    open_charges: dict[int, Decimal] = {}
    try:
        from modules.catalog.models import Product
        from modules.hotel.breakfast_settle import sale_is_hotel_breakfast
        from modules.refunds.service import sale_outstanding_totals
        from modules.sales.models import Sale, SaleLine
        from sqlalchemy.orm import noload as _noload
        from sqlalchemy.orm import selectinload as _selectinload

        charge_rows = list(
            db.execute(
                select(RoomCharge, Sale)
                .join(Sale, Sale.id == RoomCharge.sale_id)
                .options(
                    _noload(RoomCharge.room),
                    _noload(RoomCharge.sale),
                    _selectinload(Sale.lines)
                    .selectinload(SaleLine.product)
                    .selectinload(Product.category),
                )
                .where(
                    RoomCharge.booking_id.in_(id_list),
                    RoomCharge.is_settled.is_(False),
                )
            ).all()
        )
        outstanding = sale_outstanding_totals(
            db, [int(sale.id) for _rc, sale in charge_rows]
        )
        for rc, sale in charge_rows:
            if rc.booking_id is None:
                continue
            fs = (getattr(rc, "folio_side", None) or "").strip().upper()
            if fs == "HOTEL":
                continue
            if sale_is_hotel_breakfast(db, sale):
                continue
            due = outstanding.get(int(sale.id), Decimal("0"))
            if due <= Decimal("0.0005"):
                continue
            bid = int(rc.booking_id)
            open_charges[bid] = (
                open_charges.get(bid, Decimal("0")) + due
            ).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        # لا تُسقط لوحة الشقق/قائمة الحجوزات بسبب تجميع اختياري
        open_charges = {}

    # خدمات الحجز (غير تكلفة فندق فقط)
    open_services: dict[int, Decimal] = {}
    try:
        from modules.hotel.booking_models import HotelBookingService
        from modules.hotel.folio import _is_hotel_cost_only_service
        from sqlalchemy.orm import undefer

        svc_rows = list(
            db.scalars(
                select(HotelBookingService)
                .where(HotelBookingService.booking_id.in_(id_list))
                .options(
                    undefer(HotelBookingService.charged_to_guest),
                    undefer(HotelBookingService.folio_side),
                    undefer(HotelBookingService.company_amount),
                    undefer(HotelBookingService.guest_amount),
                )
            ).all()
        )
        for svc in svc_rows:
            if _is_hotel_cost_only_service(svc):
                continue
            amt = Decimal(str(getattr(svc, "line_total", 0) or 0)).quantize(
                Decimal("0.001")
            )
            if amt <= Decimal("0.0005"):
                continue
            bid = int(svc.booking_id)
            open_services[bid] = (
                open_services.get(bid, Decimal("0")) + amt
            ).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        open_services = {}

    from sqlalchemy.orm import noload

    bookings = {
        int(b.id): b
        for b in db.scalars(
            select(HotelBooking)
            .options(
                noload(HotelBooking.room),
                noload(HotelBooking.room_type),
                noload(HotelBooking.guests),
                noload(HotelBooking.services),
                noload(HotelBooking.payments),
                noload(HotelBooking.debts),
                noload(HotelBooking.room_assignments),
            )
            .where(HotelBooking.id.in_(id_list))
        ).all()
    }

    wallet_cids: set[int] = set()
    for b in bookings.values():
        if b.booking_status in (
            BookingStatus.CANCELLED,
            BookingStatus.NO_SHOW,
            BookingStatus.LATE_CANCELLATION,
        ):
            continue
        for cid in (getattr(b, "company_customer_id", None), getattr(b, "customer_id", None)):
            if cid:
                wallet_cids.add(int(cid))
    wallets = {
        int(c.id): c
        for c in db.scalars(select(Customer).where(Customer.id.in_(list(wallet_cids)))).all()
    } if wallet_cids else {}

    for bid in id_set:
        booking = bookings.get(bid)
        if booking is None:
            continue
        if booking.booking_status in (
            BookingStatus.CANCELLED,
            BookingStatus.NO_SHOW,
            BookingStatus.LATE_CANCELLATION,
        ):
            continue
        # عرض السعر ليس ديناً محاسبياً — حتى لو رُفض أو بقي معلّقاً
        if getattr(booking, "record_kind", None) == RecordKind.QUOTATION:
            continue

        # ملخص سريع يعادل رصيد الفوليو دون build_folio لكل صف
        acc = (
            Decimal(str(booking.accommodation_total or 0))
            - Decimal(str(booking.discount_amount or 0))
        ).quantize(Decimal("0.001"))
        if acc < 0:
            acc = Decimal("0")
        pos_due = open_charges.get(bid, Decimal("0"))
        svc_due = open_services.get(bid, Decimal("0"))
        # دين مسجّل بعد المغادرة إن وُجد
        debt_due = recorded_debt.get(bid, Decimal("0"))
        paid = Decimal(str(booking.paid_amount or 0)).quantize(Decimal("0.001"))
        total = (acc + pos_due + svc_due).quantize(Decimal("0.001"))
        balance = (total - paid).quantize(Decimal("0.001"))
        due = max(Decimal("0"), balance).quantize(Decimal("0.001"))
        # إن وُجد دين مفتوح أكبر (بعد checkout) اعتمده للمستحق
        if debt_due > due:
            due = debt_due
        credit = (
            Decimal("0")
            if due > Decimal("0.0005")
            else max(Decimal("0"), -balance).quantize(Decimal("0.001"))
        )

        wallet_left = Decimal("0")
        wallet_owner_id: int | None = None
        wallet_owner_name = ""
        if due <= Decimal("0.0005"):
            for cid in (
                getattr(booking, "company_customer_id", None),
                getattr(booking, "customer_id", None),
            ):
                if not cid:
                    continue
                cust = wallets.get(int(cid))
                if cust is None:
                    continue
                bal = Decimal(str(cust.wallet_balance or 0)).quantize(Decimal("0.001"))
                if bal > wallet_left:
                    wallet_left = bal
                    wallet_owner_id = int(cust.id)
                    wallet_owner_name = (
                        (cust.company_name or cust.name or "").strip()
                        or f"عميل #{cust.id}"
                    )

        out[bid] = {
            "due": due.quantize(Decimal("0.001")),
            "credit": credit.quantize(Decimal("0.001")),
            "total": total,
            "paid": paid,
            "wallet_credit": wallet_left.quantize(Decimal("0.001")),
            "wallet_customer_id": wallet_owner_id or 0,
            "wallet_customer_name": wallet_owner_name,
        }

    # أظهر محفظة العميل مرة واحدة فقط (أحدث حجز في القائمة) لتفادي التكرار المضلل
    seen_wallets: set[int] = set()
    for bid in sorted(out.keys(), reverse=True):
        wid = int(out[bid].get("wallet_customer_id") or 0)
        wc = Decimal(str(out[bid].get("wallet_credit") or 0))
        if wid <= 0 or wc <= Decimal("0.0005"):
            out[bid]["wallet_credit"] = Decimal("0")
            out[bid]["wallet_customer_name"] = ""
            continue
        if wid in seen_wallets:
            out[bid]["wallet_credit"] = Decimal("0")
            out[bid]["wallet_customer_name"] = ""
        else:
            seen_wallets.add(wid)

    # شركة/نزيل عليه مستحق في أي حجز: المحفظة ليست رصيداً للصرف.
    owing_parties: set[int] = set()
    for bid, row in out.items():
        if Decimal(str(row.get("due") or 0)) <= Decimal("0.0005"):
            continue
        booking = bookings.get(bid)
        if booking is None:
            continue
        for cid in (
            getattr(booking, "company_customer_id", None),
            getattr(booking, "customer_id", None),
        ):
            if cid:
                owing_parties.add(int(cid))
    if owing_parties:
        for row in out.values():
            wid = int(row.get("wallet_customer_id") or 0)
            if wid in owing_parties:
                row["wallet_credit"] = Decimal("0")
                row["wallet_customer_name"] = ""
    return out



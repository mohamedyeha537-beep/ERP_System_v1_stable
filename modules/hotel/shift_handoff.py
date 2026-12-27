"""اعتماد إيراد جلسة الفندق — مثل جلسة المطعم.

التحصيل اليومي: محفظة «استقبال الفندق».
بعد الإقفال: المبالغ معلّقة حتى يعتمد أمين الخزينة ← تحويل إلى «خزينة الفندق».
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from modules.hotel.shift_models import HotelShift, HotelShiftStatus
from modules.payments.shift_carry import CLOSE_DEST_NEXT_SHIFT, is_next_shift_destination
from modules.payments.models import PaymentMethodKind, PaymentTransfer, PaymentTransferType
from modules.payments.service import (
    PaymentsError,
    ensure_hotel_reception_payment_methods,
    ensure_hotel_treasury_payment_methods,
    method_current_balance,
    record_manual_transfer,
)


class HotelShiftHandoffError(PaymentsError):
    pass


def _hotel_treasury_pending_clause():
    return or_(
        HotelShift.close_destination.is_(None),
        HotelShift.close_destination != CLOSE_DEST_NEXT_SHIFT,
    )


def issue_hotel_opening_float_transfer(
    db: Session,
    *,
    shift_id: int,
    amount: Decimal,
    user_id: int | None,
    kind: PaymentMethodKind = PaymentMethodKind.CASH,
) -> PaymentTransfer | None:
    """فكة الافتتاح: خصم من خزينة الفندق الرئيسية → محفظة الاستقبال."""
    amount = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    if amount <= 0:
        return None
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    key = _wallet_key(kind)
    src = treas[key]
    dst = recv[key]
    bal = method_current_balance(db, src.id)
    if amount > bal:
        kind_ar = "كاش" if key == "CASH" else "مصرف"
        raise HotelShiftHandoffError(
            f"رصيد «{src.name_ar}» ({bal} د.ل) لا يكفي لفكة الافتتاح ({amount} د.ل). "
            "أضف رصيداً للخزينة الرئيسية أولاً، أو افتح الجلسة بدون رصيد افتتاح."
        )
    return record_manual_transfer(
        db,
        from_payment_method_id=src.id,
        to_payment_method_id=dst.id,
        amount=amount,
        user_id=user_id,
        note=f"فكة افتتاح جلسة فندق #{shift_id} — إلى {dst.name_ar}",
        transfer_type=PaymentTransferType.MANUAL,
    )


def sum_hotel_reception_midshift_funding(
    db: Session,
    *,
    opened_at: datetime,
    end_at: datetime,
) -> tuple[Decimal, Decimal]:
    """صافي حركة درج الاستقبال أثناء الجلسة (كاش، مصرف).

    تغذية الاسترداد/تسوية العجز (`REFUND_SETTLEMENT`) تزيد الدرج فعلياً لكنها
    لم تكن تُحتسب في «المتوقع» — فظهر متوقع سالب وفائض وهمي عند الإقفال.
    فكة الافتتاح (`MANUAL` + ملاحظة فكة) تُستثنى لأنها أصلاً في opening_cash.
    نقل كاش الاستقبال إلى مصرف الاستقبال، وسحب المالك من الدرج، يُنقصان
    المتوقع حتى لا يبقى عجز وهمي بعد تصحيح وسيلة التحصيل.
    """
    from modules.payments.models import PaymentTransfer, PaymentTransferType
    from modules.payments.service import (
        TRANSFER_STATUS_POSTED,
        ensure_hotel_reception_payment_methods,
        ensure_hotel_treasury_payment_methods,
    )

    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    cash_recv, bank_recv = int(recv["CASH"].id), int(recv["BANK"].id)
    cash_treas, bank_treas = int(treas["CASH"].id), int(treas["BANK"].id)

    rows = list(
        db.execute(
            select(
                PaymentTransfer.from_payment_method_id,
                PaymentTransfer.to_payment_method_id,
                PaymentTransfer.amount,
                PaymentTransfer.transfer_type,
                PaymentTransfer.note,
            ).where(
                PaymentTransfer.created_at >= opened_at,
                PaymentTransfer.created_at < end_at,
                PaymentTransfer.status == TRANSFER_STATUS_POSTED,
                or_(
                    PaymentTransfer.to_payment_method_id.in_((cash_recv, bank_recv)),
                    PaymentTransfer.from_payment_method_id.in_((cash_recv, bank_recv)),
                ),
                or_(
                    PaymentTransfer.from_payment_method_id.in_(
                        (cash_treas, bank_treas, cash_recv, bank_recv)
                    ),
                    PaymentTransfer.to_payment_method_id.in_(
                        (cash_treas, bank_treas, cash_recv, bank_recv)
                    ),
                ),
            )
        ).all()
    )

    cash_net = Decimal("0")
    bank_net = Decimal("0")
    for from_id, to_id, amount, ttype, note in rows:
        amt = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        note_s = (note or "").strip()
        is_opening_float = "فكة افتتاح" in note_s
        is_refund_fund = ttype == PaymentTransferType.REFUND_SETTLEMENT
        is_manual_topup = ttype == PaymentTransferType.MANUAL and not is_opening_float
        is_owner_draw = ttype == PaymentTransferType.OWNER_DRAW
        if not (is_refund_fund or is_manual_topup or is_owner_draw):
            continue
        # خزينة → استقبال = تمويل موجب للدرج
        if int(from_id) == cash_treas and int(to_id) == cash_recv:
            cash_net += amt
        elif int(from_id) == bank_treas and int(to_id) == bank_recv:
            bank_net += amt
        # استقبال → خزينة = سحب من الدرج (عكس التغذية)
        elif int(from_id) == cash_recv and int(to_id) == cash_treas:
            cash_net -= amt
        elif int(from_id) == bank_recv and int(to_id) == bank_treas:
            bank_net -= amt
        # نقل داخل درج الاستقبال: الكاش يخرج والمصرف يدخل
        elif int(from_id) == cash_recv and int(to_id) == bank_recv:
            cash_net -= amt
            bank_net += amt
        elif int(from_id) == bank_recv and int(to_id) == cash_recv:
            bank_net -= amt
            cash_net += amt
        # سحب للمالك يخرج من درج الاستقبال ولا يبقى ضمن المتوقع
        elif is_owner_draw and int(from_id) == cash_recv:
            cash_net -= amt
        elif is_owner_draw and int(from_id) == bank_recv:
            bank_net -= amt
    return cash_net.quantize(Decimal("0.001")), bank_net.quantize(Decimal("0.001"))


def absorb_reception_balances_into_opening(
    db: Session,
    shift: HotelShift,
) -> tuple[Decimal, Decimal]:
    """يضيف فائض محافظ الاستقبال إلى افتتاحي الجلسة (بدون تحويل من الخزينة).

    لا يُستوعَب ما تطالب به جلسات بانتظار اعتماد الخزينة — وإلا تزدوج المطالبة
    على نفس المال (#81 معلّقة و#82 تفتح باستيعاب نفس الرصيد).
    """
    recv = ensure_hotel_reception_payment_methods(db)
    leftover_c = method_current_balance(db, recv["CASH"].id).quantize(Decimal("0.001"))
    leftover_b = method_current_balance(db, recv["BANK"].id).quantize(Decimal("0.001"))
    claim_c, claim_b = _pending_hotel_treasury_claims(db)
    free_c = max(leftover_c - claim_c, Decimal("0")).quantize(Decimal("0.001"))
    free_b = max(leftover_b - claim_b, Decimal("0")).quantize(Decimal("0.001"))
    add_c = free_c if free_c > Decimal("0.0005") else Decimal("0")
    add_b = free_b if free_b > Decimal("0.0005") else Decimal("0")
    if add_c <= 0 and add_b <= 0:
        return Decimal("0"), Decimal("0")
    oc = Decimal(str(shift.opening_cash or 0)).quantize(Decimal("0.001"))
    ob = Decimal(str(getattr(shift, "opening_bank", None) or 0)).quantize(Decimal("0.001"))
    shift.opening_cash = (oc + add_c).quantize(Decimal("0.001"))
    shift.opening_bank = (ob + add_b).quantize(Decimal("0.001"))
    note = (
        f"استيعاب رصيد استقبال عند الافتتاح "
        f"(كاش {add_c} / مصرف {add_b})"
    )
    if claim_c > Decimal("0.0005") or claim_b > Decimal("0.0005"):
        note += f" — بعد حجز مطالبات معلّقة كاش {claim_c} / مصرف {claim_b}"
    prev = (shift.opening_note or "").strip()
    shift.opening_note = f"{prev} — {note}".strip(" —") if prev else note
    db.flush()
    return add_c, add_b


def repair_understated_opening_from_wallet_gap(
    db: Session,
    shift: HotelShift,
    *,
    end_at: datetime | None = None,
) -> tuple[Decimal, Decimal]:
    """يصحّح افتتاحياً ناقصاً عندما سُحب رصيد متبقٍ أثناء الجلسة دون احتسابه عند الفتح.

    العلامة: محفظة الاستقبال − المتوقع = فجوة موجبة ≤ سحب منتصف الجلسة.
    مثال: افتتاحي 0 + سحب 18/2190 → متوقع سالب بينما المحفظة = قبض الجلسة فقط.
    """
    from app.datetime_local import ensure_utc
    from modules.hotel.shift_close_rows import resolve_hotel_shift_close_expectation

    if shift.status != HotelShiftStatus.OPEN:
        return Decimal("0"), Decimal("0")

    now = end_at or datetime.now(timezone.utc)
    opened = ensure_utc(shift.opened_at) or now
    end = ensure_utc(now) or now
    fund_c, fund_b = sum_hotel_reception_midshift_funding(
        db, opened_at=opened, end_at=end
    )
    if fund_c >= Decimal("-0.0005") and fund_b >= Decimal("-0.0005"):
        return Decimal("0"), Decimal("0")

    _act, exp_c, exp_b, _, _ = resolve_hotel_shift_close_expectation(
        db, shift, end_at=end, repair_opening=False
    )

    recv = ensure_hotel_reception_payment_methods(db)
    w_c = method_current_balance(db, recv["CASH"].id).quantize(Decimal("0.001"))
    w_b = method_current_balance(db, recv["BANK"].id).quantize(Decimal("0.001"))

    added_c = Decimal("0")
    added_b = Decimal("0")
    gap_c = (w_c - exp_c).quantize(Decimal("0.001"))
    gap_b = (w_b - exp_b).quantize(Decimal("0.001"))
    withdrawn_c = (-fund_c) if fund_c < 0 else Decimal("0")
    withdrawn_b = (-fund_b) if fund_b < 0 else Decimal("0")

    if (
        gap_c > Decimal("0.0005")
        and withdrawn_c > Decimal("0.0005")
        and gap_c <= withdrawn_c + Decimal("0.050")
    ):
        oc = Decimal(str(shift.opening_cash or 0)).quantize(Decimal("0.001"))
        shift.opening_cash = (oc + gap_c).quantize(Decimal("0.001"))
        added_c = gap_c
    if (
        gap_b > Decimal("0.0005")
        and withdrawn_b > Decimal("0.0005")
        and gap_b <= withdrawn_b + Decimal("0.050")
    ):
        ob = Decimal(str(getattr(shift, "opening_bank", None) or 0)).quantize(
            Decimal("0.001")
        )
        shift.opening_bank = (ob + gap_b).quantize(Decimal("0.001"))
        added_b = gap_b

    if added_c > 0 or added_b > 0:
        note = (
            f"تصحيح افتتاحي (رصيد استقبال سابق سُحب أثناء الجلسة) "
            f"كاش +{added_c} / مصرف +{added_b}"
        )
        prev = (shift.opening_note or "").strip()
        shift.opening_note = f"{prev} — {note}".strip(" —") if prev else note
        db.flush()
    return added_c, added_b


def sweep_remaining_reception_to_treasury_after_handoff(
    db: Session,
    *,
    shift_id: int,
    user_id: int | None,
) -> list[PaymentTransfer]:
    """كان يُكنس كل رصيد الاستقبال بعد اعتماد أي جلسة — وهذا يسرق مال الجلسات الأخرى.

    المحفظة مشتركة؛ كنس المتبقي بعد اعتماد جلسة قديمة (#48 مثلاً) نقل مال
    جلسات لاحقة (#80/#81) إلى الخزينة وترك طابور الاعتماد بمطالبات على رصيد صفر.

    الاعتماد ينقل فقط مبلغ الجلسة المعتمدة — لا يكنس الباقي.
    """
    del db, shift_id, user_id  # واجهة ثابتة؛ لا تحويلات
    return []


def _pending_hotel_treasury_claims(db: Session) -> tuple[Decimal, Decimal]:
    """مبالغ الجلسات المغلقة بانتظار اعتماد الخزينة (بعد خصم تسليمات عهدة)."""
    from modules.payments.shift_carry import money3
    from modules.payments.shift_handovers import handed_claimed_totals

    cash = Decimal("0.000")
    bank = Decimal("0.000")
    for sh in list_hotel_shifts_pending_handoff(db, limit=200):
        handed_c, handed_b = handed_claimed_totals(db, hotel_shift_id=sh.id)
        raw_c = sh.counted_cash if sh.counted_cash is not None else sh.expected_cash
        raw_b = sh.counted_bank if sh.counted_bank is not None else sh.expected_bank
        cash += max(money3(raw_c) - handed_c, money3(0))
        bank += max(money3(raw_b) - handed_b, money3(0))
    return cash.quantize(Decimal("0.001")), bank.quantize(Decimal("0.001"))


def _shift_drawer_shortfall_for_payout(
    db: Session,
    *,
    payout_pm,
    amount: Decimal,
) -> Decimal:
    """عجز درج الجلسة المفتوحة إذا صُرف هذا المبلغ دون تغذية.

    المحفظة المحاسبية قد تكون موجبة من تحصيل جلسة سابقة، لكن «متوقع الدرج»
    يحسب افتتاح الجلسة + حركات الجلسة فقط — لذا يُفترض تغذية من الخزينة.
    """
    from app.datetime_local import ensure_utc
    from modules.hotel.shift_activity import compute_hotel_shift_activity
    from modules.hotel.shift_close_rows import hotel_shift_expected_drawers
    from modules.hotel.shift_models import HotelShiftStatus
    from modules.hotel.shift_service import get_open_shift

    open_shift = get_open_shift(db)
    if open_shift is None or open_shift.status != HotelShiftStatus.OPEN:
        return Decimal("0")
    now = datetime.now(timezone.utc)
    opened = ensure_utc(open_shift.opened_at) or now
    activity = compute_hotel_shift_activity(db, opened, now)
    exp_cash, exp_bank, _, _ = hotel_shift_expected_drawers(
        db, open_shift, activity, end_at=now
    )
    key = _wallet_key(payout_pm.kind)
    expected = exp_cash if key == "CASH" else exp_bank
    need = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    projected = (expected - need).quantize(Decimal("0.001"))
    if projected >= Decimal("-0.0005"):
        return Decimal("0")
    return (-projected).quantize(Decimal("0.001"))


def _fund_reception_from_treasury(
    db: Session,
    *,
    payout_pm,
    amount: Decimal,
    user_id: int | None,
    context: str,
) -> PaymentTransfer:
    """تحويل من خزينة الفندق → استقبال مع التحقق من الرصيد."""
    need = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    if need <= Decimal("0.0005"):
        raise HotelShiftHandoffError("مبلغ التغذية غير صالح.")
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    key = _wallet_key(payout_pm.kind)
    src = treas[key]
    dst = recv[key]
    treas_bal = method_current_balance(db, src.id)
    if need > treas_bal + Decimal("0.0005"):
        kind_ar = "كاش" if key == "CASH" else "مصرف"
        raise HotelShiftHandoffError(
            f"رصيد «{src.name_ar}» ({treas_bal} د.ل) لا يغطي التغذية المطلوبة "
            f"({need} د.ل) لـ{context}. أضف رصيد {kind_ar} لخزينة الفندق أولاً."
        )
    return record_manual_transfer(
        db,
        from_payment_method_id=src.id,
        to_payment_method_id=dst.id,
        amount=need,
        user_id=user_id,
        note=f"تغذية {dst.name_ar} لـ{context} ({need} د.ل)",
        transfer_type=PaymentTransferType.REFUND_SETTLEMENT,
    )


def ensure_hotel_reception_funded_for_payout(
    db: Session,
    *,
    payout_pm,
    amount: Decimal,
    user_id: int | None,
    context: str = "استرداد حجز",
) -> PaymentTransfer | None:
    """قبل صرف من محفظة الاستقبال: تغذيتها من خزينة الفندق إن لزم.

    يُحسب العجز كأقصى بين:
    - عجز المحفظة المحاسبية (GL)
    - عجز درج الجلسة المفتوحة (افتتاح + حركات الجلسة)
    """
    from modules.payments.models import PaymentMethod
    from modules.payments.service import is_hotel_reception_payment_method

    if not isinstance(payout_pm, PaymentMethod):
        payout_pm = db.get(PaymentMethod, int(payout_pm or 0))
    if payout_pm is None or not is_hotel_reception_payment_method(payout_pm):
        return None
    need = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    if need <= 0:
        return None
    bal = method_current_balance(db, payout_pm.id).quantize(Decimal("0.001"))
    gl_shortfall = max(Decimal("0"), (need - bal).quantize(Decimal("0.001")))
    drawer_shortfall = _shift_drawer_shortfall_for_payout(
        db, payout_pm=payout_pm, amount=need
    )
    shortfall = max(gl_shortfall, drawer_shortfall)
    if shortfall <= Decimal("0.0005"):
        return None
    return _fund_reception_from_treasury(
        db,
        payout_pm=payout_pm,
        amount=shortfall,
        user_id=user_id,
        context=context,
    )


def hotel_reception_wallet_deficits(db: Session) -> list[tuple[str, Decimal]]:
    """محافظ استقبال الفندق ذات الرصيد السالب (اسم، رصيد)."""
    recv = ensure_hotel_reception_payment_methods(db)
    out: list[tuple[str, Decimal]] = []
    for key in ("CASH", "BANK"):
        pm = recv[key]
        bal = method_current_balance(db, pm.id).quantize(Decimal("0.001"))
        if bal < -Decimal("0.0005"):
            out.append((pm.name_ar, bal))
    return out


def reconcile_open_shift_drawer_before_close(
    db: Session,
    shift: HotelShift,
    *,
    user_id: int | None,
) -> list[PaymentTransfer]:
    """تغذية الدرج إذا المتوقع سالباً قبل الإقفال (استرداد دون تغذية مسجّلة)."""
    from app.datetime_local import ensure_utc
    from modules.hotel.shift_activity import compute_hotel_shift_activity
    from modules.hotel.shift_close_rows import hotel_shift_expected_drawers

    now = datetime.now(timezone.utc)
    opened = ensure_utc(shift.opened_at) or now
    activity = compute_hotel_shift_activity(db, opened, now)
    exp_cash, exp_bank, _, _ = hotel_shift_expected_drawers(
        db, shift, activity, end_at=now
    )
    recv = ensure_hotel_reception_payment_methods(db)
    done: list[PaymentTransfer] = []
    for key, expected in (("CASH", exp_cash), ("BANK", exp_bank)):
        exp = Decimal(str(expected or 0)).quantize(Decimal("0.001"))
        if exp >= Decimal("-0.0005"):
            continue
        shortfall = (-exp).quantize(Decimal("0.001"))
        tf = _fund_reception_from_treasury(
            db,
            payout_pm=recv[key],
            amount=shortfall,
            user_id=user_id,
            context=f"تسوية درج جلسة #{shift.id} قبل الإقفال",
        )
        done.append(tf)
    return done


def reconcile_hotel_reception_wallet_deficits(
    db: Session,
    *,
    user_id: int | None,
    context: str = "تسوية عجز استقبال",
) -> list[PaymentTransfer]:
    """تحويل من خزينة الفندق → استقبال لتصفير أي رصيد سالب على 1114/1124."""
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    done: list[PaymentTransfer] = []
    for key in ("CASH", "BANK"):
        pm = recv[key]
        bal = method_current_balance(db, pm.id).quantize(Decimal("0.001"))
        if bal >= -Decimal("0.0005"):
            continue
        shortfall = (-bal).quantize(Decimal("0.001"))
        src = treas[key]
        treas_bal = method_current_balance(db, src.id).quantize(Decimal("0.001"))
        if shortfall > treas_bal + Decimal("0.0005"):
            kind_ar = "كاش" if key == "CASH" else "مصرف"
            raise HotelShiftHandoffError(
                f"تعذّر {context}: عجز «{pm.name_ar}» {bal} د.ل "
                f"لكن «{src.name_ar}» يحتوي {treas_bal} د.ل فقط. "
                f"أضف رصيد {kind_ar} لخزينة الفندق."
            )
        tf = record_manual_transfer(
            db,
            from_payment_method_id=src.id,
            to_payment_method_id=pm.id,
            amount=shortfall,
            user_id=user_id,
            note=f"{context} — {shortfall} د.ل إلى {pm.name_ar}",
            transfer_type=PaymentTransferType.REFUND_SETTLEMENT,
        )
        done.append(tf)
    return done


def parse_handoff_amount(raw: str | None) -> Decimal | None:
    s = (raw or "").strip().replace(",", ".")
    if not s:
        return None
    try:
        d = Decimal(s).quantize(Decimal("0.001"))
    except Exception as exc:
        raise HotelShiftHandoffError("مبلغ غير صالح.") from exc
    if d < 0:
        raise HotelShiftHandoffError("المبلغ لا يمكن أن يكون سالباً.")
    return d


@dataclass
class HotelShiftHandoffPanel:
    shift_id: int
    closed_at: datetime | None
    operator_label: str
    cash_amount: Decimal
    bank_amount: Decimal
    expected_cash: Decimal
    expected_bank: Decimal
    total_amount: Decimal
    can_approve: bool
    handoff_at: datetime | None
    treasury_cash_balance: Decimal
    treasury_bank_balance: Decimal


def mark_legacy_hotel_shifts_handed_off(db: Session) -> int:
    """مرة واحدة: جلسات أُغلقت قبل الميزة (كان النقد يدخل الخزينة مباشرة)."""
    from modules.settings.service import get_setting, set_setting

    if (get_setting(db, "hotel_shift_handoff_legacy_stamped") or "").strip() == "1":
        return 0
    result = db.execute(
        update(HotelShift)
        .where(
            HotelShift.status == HotelShiftStatus.CLOSED,
            HotelShift.treasury_handoff_at.is_(None),
            HotelShift.closed_at.is_not(None),
        )
        .values(treasury_handoff_at=HotelShift.closed_at)
    )
    set_setting(db, "hotel_shift_handoff_legacy_stamped", "1")
    db.flush()
    return int(result.rowcount or 0)


def get_next_hotel_shift_pending_handoff(db: Session) -> HotelShift | None:
    return db.execute(
        select(HotelShift)
        .options(
            selectinload(HotelShift.employee),
            selectinload(HotelShift.user),
        )
        .where(
            HotelShift.status == HotelShiftStatus.CLOSED,
            HotelShift.treasury_handoff_at.is_(None),
            _hotel_treasury_pending_clause(),
        )
        .order_by(HotelShift.id.asc())
        .limit(1)
    ).scalar_one_or_none()


def count_hotel_shifts_pending_handoff(db: Session) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(HotelShift)
            .where(
                HotelShift.status == HotelShiftStatus.CLOSED,
                HotelShift.treasury_handoff_at.is_(None),
                _hotel_treasury_pending_clause(),
            )
        ).scalar_one()
        or 0
    )


def list_hotel_shifts_pending_handoff(
    db: Session, *, limit: int = 50
) -> list[HotelShift]:
    return list(
        db.execute(
            select(HotelShift)
            .options(
                selectinload(HotelShift.employee),
                selectinload(HotelShift.user),
            )
            .where(
                HotelShift.status == HotelShiftStatus.CLOSED,
                HotelShift.treasury_handoff_at.is_(None),
                _hotel_treasury_pending_clause(),
            )
            .order_by(HotelShift.id.asc())
            .limit(max(1, min(int(limit), 200)))
        )
        .scalars()
        .all()
    )


def _operator_label(sh: HotelShift) -> str:
    if getattr(sh, "employee", None) is not None and sh.employee.full_name_ar:
        return sh.employee.full_name_ar
    if getattr(sh, "user", None) is not None and sh.user.username:
        return sh.user.username
    return f"جلسة فندق #{sh.id}"


def build_hotel_shift_handoff_panel(db: Session) -> HotelShiftHandoffPanel | None:
    sh = get_next_hotel_shift_pending_handoff(db)
    if sh is None:
        return None
    treas = ensure_hotel_treasury_payment_methods(db)
    cash_amt = Decimal(str(sh.counted_cash if sh.counted_cash is not None else sh.expected_cash or 0)).quantize(
        Decimal("0.001")
    )
    bank_amt = Decimal(str(sh.counted_bank if sh.counted_bank is not None else sh.expected_bank or 0)).quantize(
        Decimal("0.001")
    )
    return HotelShiftHandoffPanel(
        shift_id=sh.id,
        closed_at=sh.closed_at,
        operator_label=_operator_label(sh),
        cash_amount=cash_amt,
        bank_amount=bank_amt,
        expected_cash=Decimal(str(sh.expected_cash or 0)).quantize(Decimal("0.001")),
        expected_bank=Decimal(str(sh.expected_bank or 0)).quantize(Decimal("0.001")),
        total_amount=(cash_amt + bank_amt).quantize(Decimal("0.001")),
        can_approve=True,
        handoff_at=None,
        treasury_cash_balance=method_current_balance(db, treas["CASH"].id),
        treasury_bank_balance=method_current_balance(db, treas["BANK"].id),
    )


def _wallet_key(kind: PaymentMethodKind | str) -> str:
    raw = getattr(kind, "value", kind)
    s = str(raw or "").strip().upper()
    if s in ("CASH", "PAYMENTMETHODKIND.CASH"):
        return "CASH"
    return "BANK"


def _transfer_reception_to_treasury(
    db: Session,
    *,
    kind: PaymentMethodKind | str,
    amount: Decimal,
    shift_id: int,
    user_id: int | None,
    note_suffix: str = "",
) -> Decimal:
    amount = Decimal(str(amount or 0)).quantize(Decimal("0.001"))
    if amount <= 0:
        return Decimal("0")
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    key = _wallet_key(kind)
    src = recv[key]
    dst = treas[key]
    bal = method_current_balance(db, src.id)
    # لا نمنع إن نقصت محفظة الاستقبال قليلاً (عجز معدود) — نُحوِّل min(amount, bal) إن rصيد جزئي
    xfer = amount
    if bal + Decimal("0.0005") < amount:
        kind_ar = "كاش" if key == "CASH" else "مصرف"
        cash_bal = method_current_balance(db, recv["CASH"].id)
        bank_bal = method_current_balance(db, recv["BANK"].id)
        if bal <= Decimal("0.0005"):
            raise HotelShiftHandoffError(
                f"رصيد محفظة استقبال الفندق ({kind_ar}) غير كافٍ "
                f"للتحويل {amount} د.ل (المتوفر: {bal} د.ل). "
                f"أرصدة الاستقبال الآن — كاش: {cash_bal} · مصرف: {bank_bal} د.ل. "
                "تحقق من أن التحصيل جرى على «استقبال الفندق» وليس على حساب آخر، "
                "وأن مبلغ الاعتماد (كاش/مصرف) يطابق وسيلة الدفع المستخدمة."
            )
        xfer = bal.quantize(Decimal("0.001"))
    record_manual_transfer(
        db,
        from_payment_method_id=src.id,
        to_payment_method_id=dst.id,
        amount=xfer,
        user_id=user_id,
        note=f"اعتماد وتحويل جلسة فندق #{shift_id} — من {src.name_ar}{note_suffix}",
        transfer_type=PaymentTransferType.SHIFT_HANDOFF,
    )
    return xfer


def _sum_legacy_reception_sweeps(
    db: Session, *, since: datetime | None
) -> tuple[Decimal, Decimal]:
    """مجموع كنس «متبقي استقبال بعد اعتماد» التاريخي (استقبال→خزينة)."""
    recv = ensure_hotel_reception_payment_methods(db)
    treas = ensure_hotel_treasury_payment_methods(db)
    cash_recv, bank_recv = int(recv["CASH"].id), int(recv["BANK"].id)
    cash_treas, bank_treas = int(treas["CASH"].id), int(treas["BANK"].id)
    stmt = select(PaymentTransfer).where(
        PaymentTransfer.transfer_type == PaymentTransferType.SHIFT_HANDOFF,
        PaymentTransfer.note.contains("متبقي استقبال بعد اعتماد جلسة فندق"),
    )
    if since is not None:
        stmt = stmt.where(PaymentTransfer.created_at >= since)
    cash = Decimal("0.000")
    bank = Decimal("0.000")
    for tf in db.scalars(stmt).all():
        amt = Decimal(str(tf.amount or 0)).quantize(Decimal("0.001"))
        if amt <= 0:
            continue
        if int(tf.from_payment_method_id) == cash_recv and int(tf.to_payment_method_id) == cash_treas:
            cash += amt
        elif int(tf.from_payment_method_id) == bank_recv and int(tf.to_payment_method_id) == bank_treas:
            bank += amt
    return cash.quantize(Decimal("0.001")), bank.quantize(Decimal("0.001"))


def _sum_settled_without_transfer_claims(db: Session) -> tuple[Decimal, Decimal]:
    """جلسات اعتُمدت دون تحويل استقبال→خزينة (المال سبق كنسه)."""
    cash = Decimal("0.000")
    bank = Decimal("0.000")
    rows = list(
        db.scalars(
            select(HotelShift).where(
                HotelShift.status == HotelShiftStatus.CLOSED,
                HotelShift.treasury_handoff_at.is_not(None),
                HotelShift.closing_note.contains("سبق في الخزينة"),
            )
        ).all()
    )
    for sh in rows:
        cash += Decimal(str(sh.counted_cash or 0)).quantize(Decimal("0.001"))
        bank += Decimal(str(sh.counted_bank or 0)).quantize(Decimal("0.001"))
    return cash.quantize(Decimal("0.001")), bank.quantize(Decimal("0.001"))


def cap_reception_handoff(
    *,
    requested_cash: Decimal,
    requested_bank: Decimal,
    wallet_cash: Decimal,
    wallet_bank: Decimal,
    newer_cash: Decimal,
    newer_bank: Decimal,
    collected_cash: Decimal,
    collected_bank: Decimal,
) -> tuple[Decimal, Decimal, str]:
    """يمنع تحويل مال جلسة أحدث، ويغطي ما أُخذ سابقاً إن كان محصّلاً فعلاً.

    يعيد (المبلغ الذي يُنقل كاش، مصرف، ملاحظة إن كان الباقي سبق إلى الخزينة).
    """
    eps = Decimal("0.0005")
    requested_cash = Decimal(str(requested_cash or 0)).quantize(Decimal("0.001"))
    requested_bank = Decimal(str(requested_bank or 0)).quantize(Decimal("0.001"))
    wallet_cash = Decimal(str(wallet_cash or 0)).quantize(Decimal("0.001"))
    wallet_bank = Decimal(str(wallet_bank or 0)).quantize(Decimal("0.001"))
    newer_cash = Decimal(str(newer_cash or 0)).quantize(Decimal("0.001"))
    newer_bank = Decimal(str(newer_bank or 0)).quantize(Decimal("0.001"))
    collected_cash = Decimal(str(collected_cash or 0)).quantize(Decimal("0.001"))
    collected_bank = Decimal(str(collected_bank or 0)).quantize(Decimal("0.001"))
    if requested_cash < 0 or requested_bank < 0:
        raise HotelShiftHandoffError("مبالغ التحويل لا يمكن أن تكون سالبة.")
    attributable_cash = max(wallet_cash - newer_cash, Decimal("0")).quantize(Decimal("0.001"))
    attributable_bank = max(wallet_bank - newer_bank, Decimal("0")).quantize(Decimal("0.001"))
    transfer_cash = min(requested_cash, attributable_cash, wallet_cash).quantize(Decimal("0.001"))
    transfer_bank = min(requested_bank, attributable_bank, wallet_bank).quantize(Decimal("0.001"))
    short_cash = (requested_cash - transfer_cash).quantize(Decimal("0.001"))
    short_bank = (requested_bank - transfer_bank).quantize(Decimal("0.001"))
    if short_cash <= eps and short_bank <= eps:
        return transfer_cash, transfer_bank, ""
    cash_proven = short_cash <= eps or collected_cash + eps >= requested_cash
    bank_proven = short_bank <= eps or collected_bank + eps >= requested_bank
    if cash_proven and bank_proven:
        note = (
            "اعتماد بدون تحويل مكرر — مال هذه الجلسة غادر الاستقبال مع اعتماد جلسات أقدم "
            f"(يُنقل الآن كاش {transfer_cash} / مصرف {transfer_bank}؛ "
            f"سبق إلى الخزينة كاش {short_cash} / مصرف {short_bank}). "
            "لا يُخصم من الموظف."
        )
        return transfer_cash, transfer_bank, note
    raise HotelShiftHandoffError(
        "لا يمكن تنفيذ هذا التحويل لأنه يأخذ مال جلسات أحدث ما زال بانتظار الاعتماد. "
        f"الحد الأقصى لهذه الجلسة — كاش: {attributable_cash} · مصرف: {attributable_bank}. "
        f"المطلوب — كاش: {requested_cash} · مصرف: {requested_bank}. "
        f"رصيد الاستقبال — كاش: {wallet_cash} · مصرف: {wallet_bank}."
    )


def _newer_pending_handoff_claims(
    db: Session, shift_id: int | None
) -> tuple[Decimal, Decimal]:
    """مطالبات الجلسات الأحدث التي ما زالت بانتظار الخزينة."""
    from modules.payments.shift_carry import money3
    from modules.payments.shift_handovers import handed_claimed_totals

    cash = Decimal("0.000")
    bank = Decimal("0.000")
    for sh in list_hotel_shifts_pending_handoff(db, limit=200):
        if shift_id is not None and int(sh.id) <= int(shift_id):
            continue
        handed_c, handed_b = handed_claimed_totals(db, hotel_shift_id=sh.id)
        raw_c = sh.counted_cash if sh.counted_cash is not None else sh.expected_cash
        raw_b = sh.counted_bank if sh.counted_bank is not None else sh.expected_bank
        cash += max(money3(raw_c) - handed_c, money3(0))
        bank += max(money3(raw_b) - handed_b, money3(0))
    return cash.quantize(Decimal("0.001")), bank.quantize(Decimal("0.001"))


def _shift_collected_on_reception(
    db: Session, shift: HotelShift | None
) -> tuple[Decimal, Decimal]:
    """ما حصّلته الجلسة فعلاً على محفظتي الاستقبال بعد المصروف.

    يشمل شحن المحفظة وتمويل منتصف الوردية — نفس مكوّنات متوقع الدرج —
    حتى يعمل مسار «سبق إلى الخزينة» عند حجز جلسات أحدث جزءاً من الرصيد.
    """
    if shift is None:
        return Decimal("0.000"), Decimal("0.000")
    from modules.hotel.booking_models import HotelBookingPayment, HotelBookingPaymentRefund
    from modules.hotel.shift_activity import sum_hotel_wallet_topups_in_window
    from modules.hotel.shift_close_rows import _ensure_utc
    from modules.payments.models import Purchase, PurchasePayment
    from modules.payments.shift_carry import money3

    recv = ensure_hotel_reception_payment_methods(db)
    cash_id = int(recv["CASH"].id)
    bank_id = int(recv["BANK"].id)
    totals = {cash_id: Decimal("0"), bank_id: Decimal("0")}
    rows = db.execute(
        select(
            HotelBookingPayment.payment_method_id,
            func.coalesce(func.sum(HotelBookingPayment.amount), 0),
        )
        .where(
            HotelBookingPayment.hotel_shift_id == shift.id,
            HotelBookingPayment.payment_method_id.in_((cash_id, bank_id)),
        )
        .group_by(HotelBookingPayment.payment_method_id)
    ).all()
    for method_id, amount in rows:
        if method_id is not None:
            totals[int(method_id)] = Decimal(str(amount or 0))
    refund_pm = func.coalesce(
        HotelBookingPaymentRefund.payment_method_id,
        HotelBookingPayment.payment_method_id,
    )
    refunds = db.execute(
        select(
            refund_pm,
            func.coalesce(func.sum(HotelBookingPaymentRefund.amount), 0),
        )
        .join(
            HotelBookingPayment,
            HotelBookingPayment.id == HotelBookingPaymentRefund.payment_id,
        )
        .where(
            HotelBookingPayment.hotel_shift_id == shift.id,
            refund_pm.in_((cash_id, bank_id)),
        )
        .group_by(refund_pm)
    ).all()
    for method_id, amount in refunds:
        if method_id is not None:
            totals[int(method_id)] -= Decimal(str(amount or 0))
    expenses = db.execute(
        select(
            PurchasePayment.payment_method_id,
            func.coalesce(func.sum(PurchasePayment.amount), 0),
        )
        .join(Purchase, Purchase.id == PurchasePayment.purchase_id)
        .where(
            Purchase.hotel_shift_id == shift.id,
            PurchasePayment.payment_method_id.in_((cash_id, bank_id)),
        )
        .group_by(PurchasePayment.payment_method_id)
    ).all()
    for method_id, amount in expenses:
        if method_id is not None:
            totals[int(method_id)] -= Decimal(str(amount or 0))

    opened = _ensure_utc(shift.opened_at) or datetime.now(timezone.utc)
    end = _ensure_utc(shift.closed_at) or datetime.now(timezone.utc)
    w_cash, w_bank, _w_n = sum_hotel_wallet_topups_in_window(db, opened, end)
    fund_cash, fund_bank = sum_hotel_reception_midshift_funding(
        db, opened_at=opened, end_at=end
    )
    totals[cash_id] += money3(w_cash) + money3(fund_cash)
    totals[bank_id] += money3(w_bank) + money3(fund_bank)

    opening_cash = money3(shift.opening_cash)
    opening_bank = money3(shift.opening_bank)
    return (
        max(totals[cash_id] + opening_cash, Decimal("0")).quantize(Decimal("0.001")),
        max(totals[bank_id] + opening_bank, Decimal("0")).quantize(Decimal("0.001")),
    )


def _normalize_handoff_vs_wallets(
    db: Session,
    *,
    cash_amt: Decimal,
    bank_amt: Decimal,
    shift: HotelShift | None = None,
) -> tuple[Decimal, Decimal, str]:
    """يُصحّح توزيع كاش/مصرف ويعيد (كاش، مصرف، ملاحظة اعتماد إن وُجدت).

    إن نقص رصيد الاستقبال وكان المال قد دُفع سابقاً بكنس تاريخي إلى الخزينة،
    يُسمح باعتماد بدون تحويل مكرر حتى لا تتعطّل الطوابير.
    """
    cash_amt = Decimal(str(cash_amt or 0)).quantize(Decimal("0.001"))
    bank_amt = Decimal(str(bank_amt or 0)).quantize(Decimal("0.001"))
    if cash_amt < 0 or bank_amt < 0:
        raise HotelShiftHandoffError("مبالغ التحويل لا يمكن أن تكون سالبة.")
    recv = ensure_hotel_reception_payment_methods(db)
    cash_bal = method_current_balance(db, recv["CASH"].id)
    bank_bal = method_current_balance(db, recv["BANK"].id)
    newer_cash, newer_bank = _newer_pending_handoff_claims(
        db, int(shift.id) if shift is not None else None
    )
    collected_cash, collected_bank = _shift_collected_on_reception(db, shift)
    try:
        return cap_reception_handoff(
            requested_cash=cash_amt,
            requested_bank=bank_amt,
            wallet_cash=cash_bal,
            wallet_bank=bank_bal,
            newer_cash=newer_cash,
            newer_bank=newer_bank,
            collected_cash=collected_cash,
            collected_bank=collected_bank,
        )
    except HotelShiftHandoffError:
        eps = Decimal("0.0005")
        attributable_cash = max(cash_bal - newer_cash, Decimal("0")).quantize(Decimal("0.001"))
        attributable_bank = max(bank_bal - newer_bank, Decimal("0")).quantize(Decimal("0.001"))
        xfer_c = min(cash_amt, attributable_cash, cash_bal).quantize(Decimal("0.001"))
        xfer_b = min(bank_amt, attributable_bank, bank_bal).quantize(Decimal("0.001"))
        short_c = (cash_amt - xfer_c).quantize(Decimal("0.001"))
        short_b = (bank_amt - xfer_b).quantize(Decimal("0.001"))
        since = shift.opened_at if shift is not None and shift.opened_at is not None else None
        sweep_c, sweep_b = _sum_legacy_reception_sweeps(db, since=since)
        used_c, used_b = _sum_settled_without_transfer_claims(db)
        cover_c = max(sweep_c - used_c, Decimal("0"))
        cover_b = max(sweep_b - used_b, Decimal("0"))
        if short_c <= cover_c + eps and short_b <= cover_b + eps:
            note = (
                "اعتماد بدون تحويل مكرر — سبق في الخزينة "
                f"(عجز استقبال كاش {short_c} / مصرف {short_b}؛ "
                f"تغطية كنس تاريخي كاش {cover_c} / مصرف {cover_b})"
            )
            return xfer_c, xfer_b, note
        raise


def approve_hotel_shift_handoff(
    db: Session,
    *,
    shift_id: int,
    user_id: int,
    admin_username: str = "",
    handoff_cash: Decimal | None = None,
    handoff_bank: Decimal | None = None,
    handoff_note: str | None = None,
) -> HotelShiftHandoffPanel | None:
    sh = db.get(HotelShift, shift_id)
    if sh is None or sh.status != HotelShiftStatus.CLOSED:
        raise HotelShiftHandoffError("جلسة الفندق غير موجودة أو لم تُغلَق بعد.")
    if sh.treasury_handoff_at is not None:
        raise HotelShiftHandoffError("تم اعتماد وتحويل هذه الجلسة مسبقاً.")
    if is_next_shift_destination(getattr(sh, "close_destination", None)):
        raise HotelShiftHandoffError("هذه الجلسة رُحّلت للوردية التالية وليس للخزينة.")
    next_pending = get_next_hotel_shift_pending_handoff(db)
    if next_pending is None or next_pending.id != sh.id:
        if next_pending is not None:
            raise HotelShiftHandoffError(
                f"يجب اعتماد الجلسات بالترتيب. التالية: جلسة فندق #{next_pending.id}."
            )
        raise HotelShiftHandoffError("لا توجد جلسة فندق بانتظار الاعتماد.")

    from modules.payments.shift_carry import money3
    from modules.payments.shift_handovers import handed_claimed_totals

    handed_c, handed_b = handed_claimed_totals(db, hotel_shift_id=sh.id)
    raw_cash = sh.counted_cash if sh.counted_cash is not None else sh.expected_cash
    raw_bank = sh.counted_bank if sh.counted_bank is not None else sh.expected_bank
    default_cash = max(money3(raw_cash) - handed_c, money3(0))
    default_bank = max(money3(raw_bank) - handed_b, money3(0))
    cash_amt = (
        handoff_cash.quantize(Decimal("0.001"))
        if handoff_cash is not None
        else Decimal(str(default_cash or 0)).quantize(Decimal("0.001"))
    )
    bank_amt = (
        handoff_bank.quantize(Decimal("0.001"))
        if handoff_bank is not None
        else Decimal(str(default_bank or 0)).quantize(Decimal("0.001"))
    )
    asked_cash, asked_bank = cash_amt, bank_amt
    cash_amt, bank_amt, already_note = _normalize_handoff_vs_wallets(
        db, cash_amt=cash_amt, bank_amt=bank_amt, shift=sh
    )
    recv_now = ensure_hotel_reception_payment_methods(db)
    wallet_cash_before = method_current_balance(db, recv_now["CASH"].id)
    wallet_bank_before = method_current_balance(db, recv_now["BANK"].id)
    from modules.payments.shift_handovers import mark_bank_declaration_confirmed

    # المطالَب به للخزينة = المعدود ناقص ما سُلِّم كعهدة لموظف آخر (وإلا يُسجَّل عجز وهمي)
    orig_cash = (
        max(money3(sh.counted_cash) - handed_c, money3(0))
        if sh.counted_cash is not None
        else None
    )
    orig_bank = (
        max(money3(sh.counted_bank) - handed_b, money3(0))
        if sh.counted_bank is not None
        else None
    )
    from modules.payments.shift_variance_models import ShiftVarianceSource
    from modules.payments.shift_variances import record_pair_variances

    # للمقارنة مع المعدود الأصلي: المستلم = ما يُحوَّل الآن + ما سبق في الخزينة
    received_cash = cash_amt
    received_bank = bank_amt
    if already_note:
        # العجز عن المعدود يُغطّى بملاحظة السبق في الخزينة — لا عجز موظف
        received_cash = Decimal(str(orig_cash or cash_amt)).quantize(Decimal("0.001"))
        received_bank = Decimal(str(orig_bank or bank_amt)).quantize(Decimal("0.001"))

    record_pair_variances(
        db,
        source_type=ShiftVarianceSource.HOTEL_TREASURY,
        claimed_cash=orig_cash,
        received_cash=received_cash,
        claimed_bank=orig_bank,
        received_bank=received_bank,
        hotel_shift_id=sh.id,
        from_employee_id=sh.employee_id,
        note=f"اعتماد خزينة جلسة فندق #{sh.id}",
    )
    # لا نعدّل معدود الموظف — الفرق يُعلَّق في سجل العجوزات
    note_parts: list[str] = []
    who = admin_username or f"#{user_id}"
    if orig_cash is not None and received_cash != Decimal(str(orig_cash)).quantize(
        Decimal("0.001")
    ):
        note_parts.append(f"كاش {orig_cash}→{received_cash}")
    if orig_bank is not None and received_bank != Decimal(str(orig_bank)).quantize(
        Decimal("0.001")
    ):
        note_parts.append(f"مصرف {orig_bank}→{received_bank}")
    extra = (handoff_note or "").strip()
    if already_note:
        extra = (already_note + (" — " + extra if extra else "")).strip()
    if note_parts or extra:
        line = f"[اعتماد خزينة الفندق — {who}]"
        if note_parts:
            line += " تصحيح: " + "، ".join(note_parts)
        if extra:
            line += " " + extra
        prev = (sh.closing_note or "").strip()
        sh.closing_note = (prev + " | " + line).strip(" | ") if prev else line

    note_suffix = f" — {extra}" if extra else ""
    if cash_amt > Decimal("0.0005"):
        _transfer_reception_to_treasury(
            db,
            kind=PaymentMethodKind.CASH,
            amount=cash_amt,
            shift_id=shift_id,
            user_id=user_id,
            note_suffix=note_suffix,
        )
    if bank_amt > Decimal("0.0005"):
        _transfer_reception_to_treasury(
            db,
            kind=PaymentMethodKind.BANK,
            amount=bank_amt,
            shift_id=shift_id,
            user_id=user_id,
            note_suffix=note_suffix,
        )
    # لا يكنس متبقي الاستقبال — يمنع سرقة مال جلسات أخرى
    sweep_remaining_reception_to_treasury_after_handoff(
        db, shift_id=shift_id, user_id=user_id
    )
    reconcile_hotel_reception_wallet_deficits(
        db,
        user_id=user_id,
        context=f"تسوية بعد اعتماد جلسة فندق #{shift_id}",
    )
    sh.treasury_handoff_at = datetime.now(timezone.utc)
    sh.treasury_handoff_by_id = user_id
    mark_bank_declaration_confirmed(
        db, hotel_shift_id=sh.id, received_bank=received_bank, user_id=user_id
    )
    db.flush()
    try:
        from modules.notifications.treasury_hooks import emit_treasury_handoff_approved

        cashier = ""
        if getattr(sh, "employee", None) is not None:
            cashier = (sh.employee.full_name_ar or "").strip()
        emit_treasury_handoff_approved(
            db,
            shift_id=int(sh.id),
            cashier_name=cashier or admin_username,
            claimed_cash=received_cash,
            claimed_bank=received_bank,
            shift_kind="hotel",
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.session_activity.decision_log import (
            handoff_result_summary,
            record_decision,
        )
        from modules.session_activity.models import DOMAIN_HOTEL

        record_decision(
            db,
            domain=DOMAIN_HOTEL,
            action="shift_handoff",
            summary_ar=handoff_result_summary(
                shift_id=int(sh.id),
                cashier_cash=orig_cash if orig_cash is not None else asked_cash,
                cashier_bank=orig_bank if orig_bank is not None else asked_bank,
                asked_cash=asked_cash,
                asked_bank=asked_bank,
                transferred_cash=cash_amt,
                transferred_bank=bank_amt,
                wallet_cash=wallet_cash_before,
                wallet_bank=wallet_bank_before,
                note=already_note or "",
            ),
            shift_id=int(sh.id),
            user_id=user_id,
            entity_type="hotel_shift",
            entity_id=int(sh.id),
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("pos.decisions").exception(
            "فشل تسجيل اعتماد جلسة فندق #%s", sh.id
        )
    return build_hotel_shift_handoff_panel(db)


def _handoff_forward_transfers(db: Session, shift_id: int) -> list[PaymentTransfer]:
    """تحويلات اعتماد الجلسة (استقبال→خزينة) — مطابقة تامة لرقم الجلسة (#16 ≠ #163)."""
    needle = f"اعتماد وتحويل جلسة فندق #{shift_id}"
    exact = re.compile(re.escape(needle) + r"(?!\d)")
    rows = db.scalars(
        select(PaymentTransfer)
        .where(
            PaymentTransfer.transfer_type == PaymentTransferType.SHIFT_HANDOFF,
            PaymentTransfer.note.contains(needle),
        )
        .order_by(PaymentTransfer.id.asc())
    ).all()
    return [tf for tf in rows if exact.search(tf.note or "")]


_ABSORBED_OPENING_RE = re.compile(
    r"استيعاب رصيد استقبال عند الافتتاح \(كاش ([\d.]+) / مصرف ([\d.]+)\)"
)


def release_reopened_leftover_from_open_shift(
    db: Session,
    *,
    open_shift: HotelShift,
    reopened_shift: HotelShift,
) -> tuple[Decimal, Decimal]:
    """قبل إقفال الجلسة المفتوحة إدارياً لإعادة جلسة معتمدة لمسودة.

    الجلسة المفتوحة استوعبت عند فتحها ما تركه الاعتماد في الاستقبال من مال
    الجلسة المعاد فتحها؛ بعد إلغاء الاعتماد تطالب الجلسة المعاد فتحها بمعدودها
    كاملاً — فيُزال الجزء المستوعَب من افتتاحي الجلسة المفتوحة حتى لا يُطالَب
    بنفس المال مرتين.
    """
    from app.datetime_local import ensure_utc
    from modules.payments.shift_carry import money3
    from modules.payments.shift_handovers import handed_claimed_totals

    zero = Decimal("0.000")
    approved_at = ensure_utc(reopened_shift.treasury_handoff_at)
    opened_at = ensure_utc(open_shift.opened_at)
    if approved_at is None or opened_at is None or opened_at < approved_at:
        return zero, zero
    m = _ABSORBED_OPENING_RE.search(open_shift.opening_note or "")
    if m is None:
        return zero, zero
    absorbed_c, absorbed_b = money3(m.group(1)), money3(m.group(2))

    recv = ensure_hotel_reception_payment_methods(db)
    sent_c = sent_b = zero
    for tf in _handoff_forward_transfers(db, int(reopened_shift.id)):
        amt = money3(tf.amount)
        if int(tf.from_payment_method_id) == int(recv["CASH"].id):
            sent_c += amt
        elif int(tf.from_payment_method_id) == int(recv["BANK"].id):
            sent_b += amt
    handed_c, handed_b = handed_claimed_totals(db, hotel_shift_id=int(reopened_shift.id))
    left_c = max(money3(reopened_shift.counted_cash) - handed_c - sent_c, zero)
    left_b = max(money3(reopened_shift.counted_bank) - handed_b - sent_b, zero)

    oc = money3(open_shift.opening_cash)
    ob = money3(open_shift.opening_bank)
    cut_c = min(absorbed_c, left_c, oc)
    cut_b = min(absorbed_b, left_b, ob)
    if cut_c <= Decimal("0.0005") and cut_b <= Decimal("0.0005"):
        return zero, zero
    open_shift.opening_cash = money3(oc - cut_c)
    open_shift.opening_bank = money3(ob - cut_b)
    line = (
        f"[أُعيد المستوعَب لجلسة #{reopened_shift.id} عند إعادتها لمسودة: "
        f"كاش {cut_c} / مصرف {cut_b}]"
    )
    prev = (open_shift.opening_note or "").strip()
    open_shift.opening_note = f"{prev} {line}".strip()
    db.flush()
    return cut_c, cut_b


def revoke_hotel_shift_handoff(
    db: Session,
    *,
    shift_id: int,
    user_id: int,
    reason: str | None = None,
) -> None:
    """عكس اعتماد الجلسة (إعادة من خزينة الفندق → الاستقبال)."""
    sh = db.get(HotelShift, shift_id)
    if sh is None or sh.treasury_handoff_at is None:
        raise HotelShiftHandoffError("لا يوجد اعتماد لإلغائه على هذه الجلسة.")
    forwards = _handoff_forward_transfers(db, shift_id)
    if not forwards:
        note = sh.closing_note or ""
        if "سبق في الخزينة" in note:
            sh.treasury_handoff_at = None
            sh.treasury_handoff_by_id = None
            why = (reason or "").strip() or "إلغاء اعتماد"
            prev = note.strip()
            line = f"[إلغاء اعتماد بدون تحويل — {why}]"
            sh.closing_note = (prev + " | " + line).strip(" | ") if prev else line
            db.flush()
            return
        raise HotelShiftHandoffError("لم تُعثر على تحويلات اعتماد لهذه الجلسة.")
    why = (reason or "").strip() or "إلغاء اعتماد"
    for tf in reversed(forwards):
        record_manual_transfer(
            db,
            from_payment_method_id=int(tf.to_payment_method_id),
            to_payment_method_id=int(tf.from_payment_method_id),
            amount=Decimal(str(tf.amount)),
            user_id=user_id,
            note=f"إلغاء اعتماد جلسة فندق #{shift_id} — {why}",
            transfer_type=PaymentTransferType.SHIFT_HANDOFF,
        )
    sh.treasury_handoff_at = None
    sh.treasury_handoff_by_id = None
    db.flush()

"""صفوف إغلاق وردية الفندق — كاش ومصرف فقط."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from modules.hotel.shift_activity import HotelShiftActivitySummary


@dataclass(frozen=True)
class HotelShiftCloseRow:
    key: str
    name_ar: str
    subtitle: str
    kind: str
    closable: bool
    require_count: bool
    is_count: bool
    expected: Decimal | int
    sales_total: Decimal = Decimal("0")
    amount: Decimal = Decimal("0")


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hotel_shift_expected_drawers(
    db,
    shift,
    activity: HotelShiftActivitySummary,
    *,
    end_at: datetime | None = None,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """متوقع الكاش/المصرف في الدرج عند الإقفال.

    = افتتاحي + صافي تحصيل الجلسة + تغذية الخزينة أثناء الجلسة − مصروف الجلسة.

    يعيد (expected_cash, expected_bank, cash_expenses, bank_expenses).
    """
    from modules.hotel.shift_expenses import (
        sum_hotel_shift_bank_expenses,
        sum_hotel_shift_cash_expenses,
    )
    from modules.hotel.shift_handoff import sum_hotel_reception_midshift_funding

    opening = Decimal(str(getattr(shift, "opening_cash", None) or 0)).quantize(
        Decimal("0.001")
    )
    opening_bank = Decimal(str(getattr(shift, "opening_bank", None) or 0)).quantize(
        Decimal("0.001")
    )
    cash_exp = sum_hotel_shift_cash_expenses(db, shift.id)
    bank_exp = sum_hotel_shift_bank_expenses(db, shift.id)
    cash_in = (
        activity.booking_payments_cash
        + activity.meals_settled_cash
        + activity.wallet_topups_cash
    ).quantize(Decimal("0.001"))
    bank_in = (
        activity.booking_payments_bank
        + activity.meals_settled_bank
        + activity.wallet_topups_bank
    ).quantize(Decimal("0.001"))

    opened = _ensure_utc(getattr(shift, "opened_at", None)) or datetime.now(timezone.utc)
    closed = _ensure_utc(getattr(shift, "closed_at", None))
    end = _ensure_utc(end_at) or closed or datetime.now(timezone.utc)
    fund_cash, fund_bank = sum_hotel_reception_midshift_funding(
        db, opened_at=opened, end_at=end
    )

    exp_cash = (opening + cash_in + fund_cash - cash_exp).quantize(Decimal("0.001"))
    exp_bank = (opening_bank + bank_in + fund_bank - bank_exp).quantize(Decimal("0.001"))
    return exp_cash, exp_bank, cash_exp, bank_exp


def resolve_hotel_shift_close_expectation(
    db,
    shift,
    *,
    end_at: datetime | None = None,
    repair_opening: bool = True,
):
    """متوقع الإقفال + ملخص النشاط.

    المتوقع في الدرج يعتمد على:
    افتتاحي + قبض مربوط بهذه الجلسة (hotel_shift_id) + شحن محفظة النافذة
    + تغذية منتصف الجلسة − مصروف الجلسة.

    لا نجمع كل قبض النظام في نافذة الوقت (كان يضخّم المتوقع بآلاف غير موجودة في الدرج).
    """
    from modules.hotel.shift_activity import (
        compute_hotel_shift_activity,
        sum_hotel_wallet_topups_in_window,
    )
    from modules.hotel.shift_expenses import (
        sum_hotel_shift_bank_expenses,
        sum_hotel_shift_cash_expenses,
    )
    from modules.hotel.shift_handoff import (
        repair_understated_opening_from_wallet_gap,
        sum_hotel_reception_midshift_funding,
    )
    from modules.hotel.revenue_stats import hotel_collections_detail
    from modules.hotel.shift_models import HotelShiftStatus

    if (
        repair_opening
        and getattr(shift, "status", None) == HotelShiftStatus.OPEN
    ):
        try:
            repair_understated_opening_from_wallet_gap(db, shift, end_at=end_at)
        except Exception:  # noqa: BLE001
            pass

    opened = _ensure_utc(getattr(shift, "opened_at", None)) or datetime.now(timezone.utc)
    end = _ensure_utc(end_at) or _ensure_utc(getattr(shift, "closed_at", None)) or datetime.now(
        timezone.utc
    )
    # ملخص تشغيلي (حجوزات/وجبات…) للعرض — لا يُستخدم كأساس لمبلغ الدرج
    activity = compute_hotel_shift_activity(db, opened, end)

    _rows, coll = hotel_collections_detail(
        db,
        opened,
        end,
        hotel_shift_id=int(shift.id),
        include_untagged=False,
    )
    cash_exp = sum_hotel_shift_cash_expenses(db, int(shift.id))
    bank_exp = sum_hotel_shift_bank_expenses(db, int(shift.id))
    oc = Decimal(str(getattr(shift, "opening_cash", None) or 0)).quantize(
        Decimal("0.001")
    )
    ob = Decimal(str(getattr(shift, "opening_bank", None) or 0)).quantize(
        Decimal("0.001")
    )
    pay_c = Decimal(str(coll.cash_in or 0)).quantize(Decimal("0.001"))
    pay_b = Decimal(str(coll.bank_in or 0)).quantize(Decimal("0.001"))

    # شحن محفظة داخل النافذة يدخل الدرج فعلياً
    w_cash, w_bank, w_n = sum_hotel_wallet_topups_in_window(db, opened, end)
    activity.wallet_topups_cash = w_cash
    activity.wallet_topups_bank = w_bank
    activity.wallet_topup_count = w_n
    activity.booking_payments_cash = pay_c
    activity.booking_payments_bank = pay_b
    activity.booking_payment_count = int(coll.payment_count or 0)
    # تسوية وجبات الشقق لا تُضاف لدرج الاستقبال هنا — تُظهر في التقرير فقط
    activity.meals_settled_cash = Decimal("0")
    activity.meals_settled_bank = Decimal("0")

    fund_cash, fund_bank = sum_hotel_reception_midshift_funding(
        db, opened_at=opened, end_at=end
    )
    cash_in = (pay_c + w_cash).quantize(Decimal("0.001"))
    bank_in = (pay_b + w_bank).quantize(Decimal("0.001"))
    exp_cash = (oc + cash_in + fund_cash - cash_exp).quantize(Decimal("0.001"))
    exp_bank = (ob + bank_in + fund_bank - bank_exp).quantize(Decimal("0.001"))
    return activity, exp_cash, exp_bank, cash_exp, bank_exp


def validate_hotel_shift_close_counts(
    *,
    expected_cash: Decimal,
    expected_bank: Decimal,
    counted_cash: Decimal,
    counted_bank: Decimal,
    allow_large_diff: bool = False,
    db: Session | None = None,
) -> None:
    """يمنع إقفال الجلسة بأرقام تُفسد الحسابات (إدخال موظف / متوقع غير منطقي)."""
    from modules.hotel.shift_close_variance import (
        admin_override_variance_limit,
        per_leg_variance_limit,
    )

    exp_c = Decimal(str(expected_cash)).quantize(Decimal("0.001"))
    exp_b = Decimal(str(expected_bank)).quantize(Decimal("0.001"))
    cnt_c = Decimal(str(counted_cash)).quantize(Decimal("0.001"))
    cnt_b = Decimal(str(counted_bank)).quantize(Decimal("0.001"))

    if cnt_c < 0 or cnt_b < 0:
        raise ValueError(
            "المعدود لا يمكن أن يكون سالباً. "
            "أدخل ما في الدرج/الإيصالات فعلاً (0 إذا فارغ) — لا تُدخل سالباً لمطابقة المتوقع."
        )

    # خطأ شائع أولاً: إدخال |المتوقع| عندما المتوقع سالب → فائض وهمي ≈ 2×
    for label, exp, cnt in (
        ("الكاش", exp_c, cnt_c),
        ("المصرف", exp_b, cnt_b),
    ):
        if exp >= Decimal("-0.0005"):
            continue
        mirror = (-exp).quantize(Decimal("0.001"))
        if cnt > Decimal("0.500") and abs(cnt - mirror) <= Decimal("0.050"):
            raise ValueError(
                f"معدود {label} ({cnt}) يطابق القيمة المطلقة للمتوقع السالب ({mirror}). "
                "هذا خطأ شائع ويُنتج فائضاً وهمياً. أدخل ما في الدرج فعلاً (غالباً 0) لا مطلق المتوقع."
            )

    if exp_c < Decimal("-0.0005") or exp_b < Decimal("-0.0005"):
        raise ValueError(
            "متوقع الكاش أو المصرف سالب — يُمنع الإقفال لحماية الحسابات. "
            "هذا يعني صرفاً/استرداداً بدون تغذية مسجّلة في الدرج، أو حركات تحتاج مراجعة. "
            "راجع أمين الخزينة أو الأدمن قبل الإقفال (لا تحاول مطابقة السالب بإدخال رقم موجب كبير)."
        )

    # خلط كاش/مصرف: متوقع كاش ≈ 0 ومعدود كاش كبير بينما المصرف هو مصدر التحصيل
    if (
        cnt_c > Decimal("0.500")
        and abs(exp_c) <= Decimal("0.0005")
        and exp_b > Decimal("0.500")
    ):
        raise ValueError(
            "معدود الكاش أكبر من صفر بينما متوقع الكاش ≈ 0 ومتوقع المصرف موجب. "
            "لا تُدخل مبالغ المصرف في خانة الكاش — أدخل معدود الكاش الفعلي (غالباً 0) "
            "ومعدود المصرف حسب إيصالات التحويل."
        )

    leg_limit_fn = (
        admin_override_variance_limit if allow_large_diff else per_leg_variance_limit
    )

    # اعتماد الأدمن للمعدود: يتجاوز حد النسبة الضيق (لتصحيح كوارث بعد المسودة)
    # مع الإبقاء على فحوصات السالب/الخلط أعلاه.
    if allow_large_diff:
        return

    for label, exp, cnt in (
        ("الكاش", exp_c, cnt_c),
        ("المصرف", exp_b, cnt_b),
    ):
        diff = (cnt - exp).quantize(Decimal("0.001"))
        limit = leg_limit_fn(db, exp)
        if abs(diff) > limit:
            raise ValueError(
                f"فرق {label} ({diff} د.ل) أكبر من المسموح ({limit} د.ل). "
                "صحّح المعدود ليطابق الدرج والإيصالات. "
                "إن كان المتوقع النظامي خاطئاً: راجع الأدمن (اعتماد المعدود) أو ↩ مسودة من تقارير الجلسات."
            )

    total_exp = (exp_c + exp_b).quantize(Decimal("0.001"))
    total_cnt = (cnt_c + cnt_b).quantize(Decimal("0.001"))
    total_diff = abs((total_cnt - total_exp).quantize(Decimal("0.001")))
    total_limit = leg_limit_fn(db, total_exp)
    if total_diff > total_limit:
        raise ValueError(
            f"إجمالي المعدود يبعد عن المتوقع بـ {total_diff} د.ل (الحد {total_limit} د.ل). "
            "أعد العدّ أو استخدم ↩ مسودة لتصحيح جلسة سابقة قبل الإقفال."
        )


def build_hotel_shift_close_rows(
    activity: HotelShiftActivitySummary,
    *,
    expected_cash: Decimal,
    expected_bank: Decimal,
    opening_cash: Decimal | None = None,
    opening_bank: Decimal | None = None,
    cash_expenses: Decimal | None = None,
    bank_expenses: Decimal | None = None,
    handed_cash: Decimal | None = None,
    handed_bank: Decimal | None = None,
) -> list[HotelShiftCloseRow]:
    """بنود العد عند الإقفال: رصيد الكاش + رصيد المصرف فقط."""
    oc = Decimal(str(opening_cash or 0)).quantize(Decimal("0.001"))
    ob = Decimal(str(opening_bank or 0)).quantize(Decimal("0.001"))
    cx = Decimal(str(cash_expenses or 0)).quantize(Decimal("0.001"))
    bx = Decimal(str(bank_expenses or 0)).quantize(Decimal("0.001"))
    hc = Decimal(str(handed_cash or 0)).quantize(Decimal("0.001"))
    hb = Decimal(str(handed_bank or 0)).quantize(Decimal("0.001"))
    cash_in = (
        activity.booking_payments_cash
        + activity.meals_settled_cash
        + activity.wallet_topups_cash
    ).quantize(Decimal("0.001"))
    bank_in = (
        activity.booking_payments_bank
        + activity.meals_settled_bank
        + activity.wallet_topups_bank
    ).quantize(Decimal("0.001"))
    # تمويل الخزينة المستنتج من: متبقي العد + تسليم سابق − (افتتاحي + قبض − مصروف)
    # حتى لا يُعرض التسليم السابق خطأً كـ«سحب للخزينة».
    fc = (
        Decimal(str(expected_cash)) + hc - oc - cash_in + cx
    ).quantize(Decimal("0.001"))
    fb = (
        Decimal(str(expected_bank)) + hb - ob - bank_in + bx
    ).quantize(Decimal("0.001"))

    def _session_in_detail(net_in: Decimal, wallet_part: Decimal) -> str:
        if net_in < 0:
            return f"− صرف/استرداد {abs(net_in)}"
        detail = f"+ قبض الجلسة {net_in}"
        w = Decimal(str(wallet_part or 0)).quantize(Decimal("0.001"))
        if w > Decimal("0.0005"):
            detail = f"{detail} (منها شحن محفظة {w})"
        return detail

    def _money_sub(
        opening: Decimal,
        net_in: Decimal,
        funding: Decimal,
        exp: Decimal,
        handed: Decimal,
        *,
        wallet_part: Decimal,
    ) -> str:
        parts: list[str] = [f"افتتاحي {opening}", _session_in_detail(net_in, wallet_part)]
        if funding > Decimal("0.0005"):
            parts.append(f"+ تغذية خزينة {funding}")
        elif funding < Decimal("-0.0005"):
            parts.append(f"− سحب للخزينة {abs(funding)}")
        if handed > Decimal("0.0005"):
            parts.append(f"− تسليم سابق {handed}")
        if exp > Decimal("0.0005"):
            parts.append(f"− مصروف {exp}")
        return " ".join(parts)

    cash_sub = _money_sub(
        oc, cash_in, fc, cx, hc, wallet_part=activity.wallet_topups_cash
    )
    bank_sub = _money_sub(
        ob, bank_in, fb, bx, hb, wallet_part=activity.wallet_topups_bank
    )
    return [
        HotelShiftCloseRow(
            key="cash",
            name_ar="رصيد الكاش",
            subtitle=cash_sub,
            kind="cash",
            closable=True,
            require_count=True,
            is_count=False,
            expected=expected_cash,
            sales_total=expected_cash,
        ),
        HotelShiftCloseRow(
            key="bank",
            name_ar="رصيد المصرف",
            subtitle=bank_sub,
            kind="bank",
            closable=True,
            require_count=True,
            is_count=False,
            expected=expected_bank,
            sales_total=expected_bank,
        ),
    ]

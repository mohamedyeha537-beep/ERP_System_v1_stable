"""سياسة التسكين ويوم التشغيل الفندقي (Business Day).

- نهاية يوم التشغيل (افتراضياً 12:00 ظهراً).
- ليلة سابقة تُحتسب فقط إن وصل النزيل قبل (نهاية اليوم − N ساعات).
  مثال مع N=4: قبل 08:00 = ليلة سابقة؛ من 08:00 حتى 12:00 = بلا ليلة سابقة.
- لا يوجد احتساب «نصف ليلة» — الوحدات ليالٍ كاملة فقط.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.datetime_local import now_local, store_timezone
from modules.settings.service import get_bool, get_int, get_setting, set_setting

SETTING_ENABLED = "hotel_checkin_stay_policy_enabled"
SETTING_CHECKIN_TIME = "hotel_default_check_in_time"
# ساعات قبل نهاية يوم التشغيل لاحتساب ليلة سابقة (افتراضي 4 → قبل 08:00 إذا القطع 12:00)
SETTING_FULL_NIGHT_HOURS = "hotel_full_night_hours"
SETTING_HALF_NIGHT_HOURS = "hotel_half_night_hours"  # ملغى — يُفرض 0 للتوافق
SETTING_BUSINESS_CUTOFF = "hotel_business_day_cutoff"
SETTING_EARLY_POLICY = "hotel_early_checkin_policy"
SETTING_EARLY_FIXED = "hotel_early_checkin_fixed_amount"
SETTING_EARLY_PERCENT = "hotel_early_checkin_percent"

DEFAULT_CHECKIN_TIME = "14:00"
DEFAULT_PREVIOUS_NIGHT_HOURS = 4
DEFAULT_FULL_NIGHT_HOURS = DEFAULT_PREVIOUS_NIGHT_HOURS  # توافق الاسم القديم
DEFAULT_HALF_NIGHT_HOURS = 0
DEFAULT_BUSINESS_CUTOFF = "12:00"

# FREE | FULL_NIGHT | HALF | FIXED | PERCENT | BLOCK
EarlyPolicy = Literal["FREE", "FULL_NIGHT", "HALF", "FIXED", "PERCENT", "BLOCK"]
EARLY_POLICIES: tuple[str, ...] = (
    "FREE",
    "FULL_NIGHT",
    "HALF",
    "FIXED",
    "PERCENT",
    "BLOCK",
)


def _parse_hhmm(raw: str, default: str = DEFAULT_CHECKIN_TIME) -> tuple[int, int]:
    text = (raw or default).strip() or default
    parts = text.split(":")
    try:
        hour = int(parts[0])
    except (TypeError, ValueError):
        hour = 14
    try:
        minute = int(parts[1]) if len(parts) > 1 else 0
    except (TypeError, ValueError):
        minute = 0
    return max(0, min(23, hour)), max(0, min(59, minute))


def normalize_checkin_time(raw: str) -> str:
    h, m = _parse_hhmm(raw, DEFAULT_CHECKIN_TIME)
    return f"{h:02d}:{m:02d}"


def normalize_cutoff_time(raw: str) -> str:
    h, m = _parse_hhmm(raw, DEFAULT_BUSINESS_CUTOFF)
    return f"{h:02d}:{m:02d}"


def normalize_early_policy(raw: str | None) -> str:
    v = (raw or "FREE").strip().upper()
    return v if v in EARLY_POLICIES else "FREE"


@dataclass(frozen=True)
class CheckinStayPolicy:
    enabled: bool
    check_in_time: str
    full_night_hours: int  # ساعات قبل الـ cutoff لاحتساب ليلة سابقة
    half_night_hours: int  # دائماً 0 — نصف الليلة ملغى
    business_day_cutoff: str  # e.g. 12:00
    early_checkin_policy: str
    early_checkin_fixed: Decimal
    early_checkin_percent: Decimal

    @property
    def previous_night_hours(self) -> int:
        """ساعات قبل نهاية يوم التشغيل التي تُفعّل ليلة سابقة."""
        return max(0, min(48, int(self.full_night_hours)))

    def checkin_at(self, d: date) -> datetime:
        h, m = _parse_hhmm(self.check_in_time)
        return datetime(d.year, d.month, d.day, h, m, tzinfo=store_timezone())

    def cutoff_at(self, d: date) -> datetime:
        h, m = _parse_hhmm(self.business_day_cutoff, DEFAULT_BUSINESS_CUTOFF)
        return datetime(d.year, d.month, d.day, h, m, tzinfo=store_timezone())

    def previous_night_deadline_at(self, d: date) -> datetime:
        """حد ليلة سابقة: cutoff − N ساعات (مثال: 12:00 − 4س = 08:00)."""
        return self.cutoff_at(d) - timedelta(hours=self.previous_night_hours)


@dataclass(frozen=True)
class ArrivalChargePlan:
    """نتيجة تحليل وقت الوصول → ليلة محتسبة + سياسة."""

    actual_at: datetime
    first_chargeable_night: date
    billing_check_in: date  # تاريخ بداية الإقامة في التسعير/الحجز
    nights: int
    reason: str  # AFTER_MIDNIGHT | EARLY_CHECKIN | NORMAL | EARLY_DATE
    after_midnight_previous_night: bool
    early_checkin_same_day: bool
    early_fee_amount: Decimal
    early_fee_label: str
    needs_reception_confirm: bool  # عرض نافذة بعد منتصف الليل
    confirm_message: str
    block_checkin: bool
    block_message: str


def checkin_stay_policy(db: Session) -> CheckinStayPolicy:
    prev_h = get_int(db, SETTING_FULL_NIGHT_HOURS, DEFAULT_PREVIOUS_NIGHT_HOURS)
    prev_h = max(0, min(48, prev_h))
    try:
        fixed = Decimal(
            str(get_setting(db, SETTING_EARLY_FIXED, "0") or "0")
        ).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        fixed = Decimal("0")
    try:
        pct = Decimal(
            str(get_setting(db, SETTING_EARLY_PERCENT, "50") or "50")
        ).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        pct = Decimal("50")
    if pct < 0:
        pct = Decimal("0")
    if pct > 100:
        pct = Decimal("100")
    return CheckinStayPolicy(
        enabled=get_bool(db, SETTING_ENABLED, True),
        check_in_time=normalize_checkin_time(
            get_setting(db, SETTING_CHECKIN_TIME, DEFAULT_CHECKIN_TIME)
            or DEFAULT_CHECKIN_TIME
        ),
        full_night_hours=prev_h,
        half_night_hours=0,
        business_day_cutoff=normalize_cutoff_time(
            get_setting(db, SETTING_BUSINESS_CUTOFF, DEFAULT_BUSINESS_CUTOFF)
            or DEFAULT_BUSINESS_CUTOFF
        ),
        early_checkin_policy=normalize_early_policy(
            get_setting(db, SETTING_EARLY_POLICY, "FREE")
        ),
        early_checkin_fixed=fixed,
        early_checkin_percent=pct,
    )


def to_local(dt: datetime | None) -> datetime:
    if dt is None:
        return now_local()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=store_timezone())
    return dt.astimezone(store_timezone())


def charges_previous_operating_night(
    local: datetime, pol: CheckinStayPolicy | None = None, *, db: Session | None = None
) -> bool:
    """هل يُحتسب وصول هذا الوقت كليلة تشغيل سابقة؟

    مع cutoff=12:00 و N=4: قبل 08:00 نعم؛ 08:00 فأكثر حتى الظهر لا.
    """
    policy = pol or (checkin_stay_policy(db) if db is not None else None)
    if policy is None or not policy.enabled:
        return False
    local = to_local(local)
    deadline = policy.previous_night_deadline_at(local.date())
    return local < deadline


def business_date_for_instant(db: Session, when: datetime | None = None) -> date:
    """تاريخ التشغيل الفندقي: قبل حد ليلة سابقة = تاريخ اليوم السابق."""
    pol = checkin_stay_policy(db)
    local = to_local(when)
    if charges_previous_operating_night(local, pol):
        return local.date() - timedelta(days=1)
    return local.date()


def booking_billing_start(
    db: Session,
    *,
    check_in: date,
    when: datetime | None = None,
    check_in_time: str | None = None,
) -> date:
    """أول ليلة محتسبة عند إنشاء الحجز.

    وصول قبل (نهاية يوم التشغيل − N ساعات) يُحتسب كليلة اليوم السابق.
    مثال N=4 وقطع 12:00: 07:59 = ليلة سابقة؛ 08:01 = بدون ليلة سابقة.
    """
    if check_in is None:
        return check_in
    pol = checkin_stay_policy(db)
    cin = (check_in_time or "").strip()
    if cin:
        local = to_local(_combine_local(check_in, cin, pol.check_in_time))
        if charges_previous_operating_night(local, pol):
            return local.date() - timedelta(days=1)
        return local.date()
    if when is not None:
        local = to_local(when)
        if local.date() != check_in:
            return check_in
        if charges_previous_operating_night(local, pol):
            return check_in - timedelta(days=1)
        return check_in
    local_now = now_local()
    if local_now.date() != check_in:
        return check_in
    if charges_previous_operating_night(local_now, pol):
        return check_in - timedelta(days=1)
    return check_in


def _combine_local(d: date, hhmm: str, default: str) -> datetime:
    h, m = _parse_hhmm(hhmm, default)
    return datetime(d.year, d.month, d.day, h, m, tzinfo=store_timezone())


def booking_stay_units(
    db: Session,
    *,
    check_in: date,
    check_out: date,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
    when: datetime | None = None,
) -> Decimal:
    """وحدات الليالي عند إنشاء الحجز (ليالٍ كاملة فقط — بلا نصف ليلة)."""
    if check_in is None or check_out is None or check_out < check_in:
        return Decimal("0")
    # إقامة يومية: نفس يوم الوصول والمغادرة = ليلة واحدة
    if check_out == check_in:
        return Decimal("1")
    pol = checkin_stay_policy(db)
    from modules.hotel.late_checkout import late_checkout_policy

    out_pol = late_checkout_policy(db)
    local = to_local(when)
    cin_raw = (check_in_time or "").strip()
    if not cin_raw:
        if check_in == local.date():
            cin_raw = f"{local.hour:02d}:{local.minute:02d}"
        else:
            cin_raw = pol.check_in_time
    cout_raw = (check_out_time or "").strip() or out_pol.checkout_time
    arrival = _combine_local(check_in, cin_raw, pol.check_in_time)
    depart = _combine_local(check_out, cout_raw, out_pol.checkout_time)
    if depart <= arrival:
        return Decimal("0")
    billing = booking_billing_start(
        db, check_in=check_in, when=arrival, check_in_time=check_in_time
    )
    calendar = (check_out - billing).days
    if calendar >= 1:
        return Decimal(calendar)
    hours = stay_hours_between(arrival, depart)
    return stay_units_from_hours(
        hours,
        full_night_hours=pol.full_night_hours,
        half_night_hours=0,
    )


def booking_night_count(
    db: Session,
    *,
    check_in: date,
    check_out: date,
    when: datetime | None = None,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
) -> int:
    """عدد الليالي الصحيح للأعلى (للواجهات التي تحتاج عدداً صحيحاً)."""
    units = booking_stay_units(
        db,
        check_in=check_in,
        check_out=check_out,
        check_in_time=check_in_time,
        check_out_time=check_out_time,
        when=when,
    )
    if units <= 0:
        return 0
    n = int(units)
    if units > n:
        n += 1
    return max(1, n)


def stay_units_from_hours(
    hours: float | Decimal | int,
    *,
    full_night_hours: int,
    half_night_hours: int = 0,
) -> Decimal:
    """مدة الإقامة بالساعات → ليالٍ كاملة فقط (نصف الليلة ملغى)."""
    del half_night_hours  # ملغى عمداً
    del full_night_hours
    h = float(hours or 0)
    if h <= 0:
        return Decimal("0")
    # أي إقامة موجبة في نفس يوم الفوترة = ليلة كاملة واحدة
    return Decimal("1")


def stay_hours_between(start: datetime, end: datetime) -> float:
    if end.tzinfo is None and start.tzinfo is not None:
        end = end.replace(tzinfo=start.tzinfo)
    if start.tzinfo is None and end.tzinfo is not None:
        start = start.replace(tzinfo=end.tzinfo)
    secs = (end - start).total_seconds()
    if secs <= 0:
        return 0.0
    return secs / 3600.0


def compute_arrival_charge_plan(
    db: Session,
    *,
    actual_at: datetime | None = None,
    scheduled_check_in: date,
    scheduled_check_out: date,
    nightly_rate: Decimal | str | float | None = None,
    confirm_after_midnight: bool = False,
    force_waive_previous_night: bool = False,
) -> ArrivalChargePlan:
    """يحسب أول ليلة محتسبة وسياسة الدخول المبكر/ليلة سابقة."""
    pol = checkin_stay_policy(db)
    local = to_local(actual_at)
    actual_date = local.date()
    ih, im = _parse_hhmm(pol.check_in_time)

    after_midnight = charges_previous_operating_night(local, pol)
    first = scheduled_check_in
    reason = "NORMAL"
    early_same = False
    early_fee = Decimal("0")
    early_label = ""
    needs_confirm = False
    confirm_msg = ""
    block = False
    block_msg = ""

    def _booked_stay_plan(
        *,
        plan_reason: str,
        first_night: date | None = None,
        billing: date | None = None,
    ) -> ArrivalChargePlan:
        first_v = first_night or scheduled_check_in
        billing_v = billing or scheduled_check_in
        if scheduled_check_in == scheduled_check_out:
            if billing_v is None or billing_v > scheduled_check_in:
                billing_v = scheduled_check_in
        elif billing_v >= scheduled_check_out:
            billing_v = scheduled_check_out - timedelta(days=1)
        nights_v = (
            max(1, (scheduled_check_out - billing_v).days)
            if scheduled_check_out > billing_v
            else 0
        )
        if nights_v <= 0 and scheduled_check_in == scheduled_check_out:
            nights_v = 1
        return ArrivalChargePlan(
            actual_at=local,
            first_chargeable_night=first_v,
            billing_check_in=billing_v,
            nights=nights_v,
            reason=plan_reason,
            after_midnight_previous_night=False,
            early_checkin_same_day=False,
            early_fee_amount=Decimal("0"),
            early_fee_label="",
            needs_reception_confirm=False,
            confirm_message="",
            block_checkin=False,
            block_message="",
        )

    if not pol.enabled:
        first = scheduled_check_in
        if actual_date < scheduled_check_in:
            first = actual_date
            reason = "EARLY_DATE"
        return _booked_stay_plan(
            plan_reason=reason, first_night=first, billing=first
        )

    # تسجيل تسكين بعد يوم الوصول المحجوز: لا تُعاد جدولة الليالي ولا يُطلب تأكيد ليلة سابقة
    if actual_date > scheduled_check_in:
        return _booked_stay_plan(plan_reason="LATE_ADMIN_CHECKIN")

    if after_midnight:
        prev = actual_date - timedelta(days=1)
        first = prev
        reason = "AFTER_MIDNIGHT"
        needs_confirm = not confirm_after_midnight
        deadline = pol.previous_night_deadline_at(actual_date)
        confirm_msg = (
            f"وصول مبكر ({local.strftime('%Y-%m-%d %H:%M')}) قبل حد ليلة سابقة "
            f"({deadline.strftime('%H:%M')}).\n"
            f"سيُحتسب: ليلة {prev.isoformat()}\n"
            f"المغادرة المجدولة: {scheduled_check_out.isoformat()}\n"
            f"عدد الليالي: {max(0, (scheduled_check_out - prev).days)}\n"
            "سيتم الاحتفاظ بوقت الوصول الفعلي دون تغييره."
        )
        if scheduled_check_in <= prev:
            first = scheduled_check_in
            reason = "AFTER_MIDNIGHT_PREBOOKED"
        if force_waive_previous_night:
            first = actual_date
            reason = "WAIVED_PREVIOUS_NIGHT"
            needs_confirm = False
    elif actual_date < scheduled_check_in:
        first = actual_date
        reason = "EARLY_DATE"
    elif actual_date == scheduled_check_in and (local.hour, local.minute) < (ih, im):
        early_same = True
        reason = "EARLY_CHECKIN"
        first = scheduled_check_in
        rate = Decimal(str(nightly_rate or 0)).quantize(Decimal("0.001"))
        ep = pol.early_checkin_policy
        if ep == "BLOCK":
            block = True
            block_msg = (
                f"سياسة الدخول المبكر: ممنوع التسكين قبل {pol.check_in_time}. "
                "يلزم صلاحية مدير لتجاوز السياسة."
            )
        elif ep == "FULL_NIGHT":
            first = scheduled_check_in - timedelta(days=1)
            early_label = "دخول مبكر — ليلة كاملة"
        elif ep == "HALF":
            # نصف ليلة ملغى — تُعامل كليلة كاملة إضافية
            first = scheduled_check_in - timedelta(days=1)
            early_label = "دخول مبكر — ليلة كاملة"
        elif ep == "FIXED":
            early_fee = pol.early_checkin_fixed
            early_label = "دخول مبكر — مبلغ ثابت"
        elif ep == "PERCENT":
            early_fee = (rate * pol.early_checkin_percent / Decimal("100")).quantize(
                Decimal("0.001")
            )
            early_label = f"دخول مبكر — {pol.early_checkin_percent}%"

    if first < scheduled_check_in:
        billing_in = first
    else:
        billing_in = scheduled_check_in
        if after_midnight and not force_waive_previous_night:
            if scheduled_check_in > first:
                billing_in = first

    if scheduled_check_in == scheduled_check_out:
        if billing_in is None or billing_in > scheduled_check_in:
            billing_in = scheduled_check_in
    elif billing_in >= scheduled_check_out:
        billing_in = scheduled_check_out - timedelta(days=1)

    nights = max(0, (scheduled_check_out - billing_in).days)
    if nights <= 0 and scheduled_check_out >= billing_in:
        nights = 1

    return ArrivalChargePlan(
        actual_at=local,
        first_chargeable_night=first,
        billing_check_in=billing_in,
        nights=nights,
        reason=reason,
        after_midnight_previous_night=after_midnight and not force_waive_previous_night,
        early_checkin_same_day=early_same,
        early_fee_amount=early_fee,
        early_fee_label=early_label,
        needs_reception_confirm=needs_confirm,
        confirm_message=confirm_msg,
        block_checkin=block,
        block_message=block_msg,
    )


def billable_night_units(
    db: Session,
    *,
    check_in: date,
    check_out: date,
    arrival_at: datetime | None = None,
    departure_at: datetime | None = None,
    policy: CheckinStayPolicy | None = None,
    first_chargeable_night: date | None = None,
) -> Decimal:
    """وحدات الليالي القابلة للفوترة — ليالٍ كاملة فقط."""
    pol = policy or checkin_stay_policy(db)
    start_d = first_chargeable_night or check_in
    calendar = max(0, (check_out - start_d).days)
    if not pol.enabled:
        return Decimal(
            max(1, calendar) if check_out > start_d else (1 if check_out == start_d else 0)
        )

    if calendar >= 1:
        return Decimal(calendar)

    start = arrival_at
    if start is None:
        start = pol.checkin_at(start_d)
    end = departure_at
    if end is None:
        from modules.hotel.late_checkout import late_checkout_policy

        cout = late_checkout_policy(db)
        end = cout.checkout_at(check_out if check_out >= start_d else start_d)
        if end <= start:
            end = start + timedelta(hours=max(1, pol.previous_night_hours or 4))

    hours = stay_hours_between(start, end)
    units = stay_units_from_hours(
        hours,
        full_night_hours=pol.full_night_hours,
        half_night_hours=0,
    )
    if units <= 0 and (arrival_at is not None or departure_at is not None):
        return Decimal("0")
    if units <= 0 and check_out >= start_d:
        return Decimal("1")
    return units


def settings_context(db: Session) -> dict:
    pol = checkin_stay_policy(db)
    return {
        "hotel_checkin_stay_policy_enabled": pol.enabled,
        "hotel_default_check_in_time": pol.check_in_time,
        "hotel_full_night_hours": str(pol.full_night_hours),
        "hotel_half_night_hours": "0",
        "hotel_business_day_cutoff": pol.business_day_cutoff,
        "hotel_early_checkin_policy": pol.early_checkin_policy,
        "hotel_early_checkin_fixed_amount": str(pol.early_checkin_fixed),
        "hotel_early_checkin_percent": str(pol.early_checkin_percent),
        "hotel_previous_night_deadline_hint": pol.previous_night_deadline_at(
            date.today()
        ).strftime("%H:%M"),
    }


def save_checkin_stay_settings(
    db: Session,
    *,
    enabled: bool,
    check_in_time: str,
    full_night_hours: int | str,
    half_night_hours: int | str = 0,
    business_day_cutoff: str = DEFAULT_BUSINESS_CUTOFF,
    early_checkin_policy: str = "FREE",
    early_checkin_fixed: str | Decimal = "0",
    early_checkin_percent: str | Decimal = "50",
) -> None:
    from modules.settings.service import invalidate_settings_cache

    del half_night_hours  # ملغى
    try:
        prev_h = int(str(full_night_hours or str(DEFAULT_PREVIOUS_NIGHT_HOURS)).strip())
    except ValueError:
        prev_h = DEFAULT_PREVIOUS_NIGHT_HOURS
    prev_h = max(0, min(48, prev_h))
    set_setting(db, SETTING_ENABLED, "1" if enabled else "0")
    set_setting(db, SETTING_CHECKIN_TIME, normalize_checkin_time(check_in_time))
    set_setting(db, SETTING_FULL_NIGHT_HOURS, str(prev_h))
    set_setting(db, SETTING_HALF_NIGHT_HOURS, "0")
    set_setting(
        db, SETTING_BUSINESS_CUTOFF, normalize_cutoff_time(business_day_cutoff)
    )
    set_setting(db, SETTING_EARLY_POLICY, normalize_early_policy(early_checkin_policy))
    try:
        fixed = Decimal(str(early_checkin_fixed or 0)).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        fixed = Decimal("0")
    try:
        pct = Decimal(str(early_checkin_percent or 50)).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        pct = Decimal("50")
    set_setting(db, SETTING_EARLY_FIXED, str(max(Decimal("0"), fixed)))
    set_setting(
        db, SETTING_EARLY_PERCENT, str(max(Decimal("0"), min(Decimal("100"), pct)))
    )
    invalidate_settings_cache()


def ensure_checkin_stay_policy_defaults(db: Session) -> None:
    """يفعّل سياسة يوم التشغيل ونهاية اليوم 12:00 وحد ليلة سابقة 4 ساعات قبل الظهر."""
    from modules.settings.service import get_setting, invalidate_settings_cache

    enabled_raw = (get_setting(db, SETTING_ENABLED, "") or "").strip().lower()
    if enabled_raw in ("", "0", "false", "no", "off"):
        set_setting(db, SETTING_ENABLED, "1")
    cutoff_raw = (get_setting(db, SETTING_BUSINESS_CUTOFF, "") or "").strip()
    normalized = normalize_cutoff_time(cutoff_raw or DEFAULT_BUSINESS_CUTOFF)
    if not cutoff_raw or normalized != DEFAULT_BUSINESS_CUTOFF:
        ch, _cm = _parse_hhmm(normalized, DEFAULT_BUSINESS_CUTOFF)
        if not cutoff_raw or ch < 10 or ch > 14:
            set_setting(db, SETTING_BUSINESS_CUTOFF, DEFAULT_BUSINESS_CUTOFF)
        elif normalized != cutoff_raw:
            set_setting(db, SETTING_BUSINESS_CUTOFF, normalized)
    # نصف ليلة ملغى دائماً
    set_setting(db, SETTING_HALF_NIGHT_HOURS, "0")
    # إن لم تُضبط ساعات ليلة سابقة — افتراضي 4 (قبل 08:00 عند قطع 12:00)
    raw_full = (get_setting(db, SETTING_FULL_NIGHT_HOURS, "") or "").strip()
    if not raw_full:
        set_setting(db, SETTING_FULL_NIGHT_HOURS, str(DEFAULT_PREVIOUS_NIGHT_HOURS))
    invalidate_settings_cache()

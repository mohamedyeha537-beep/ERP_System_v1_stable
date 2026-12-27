"""شرائح سعر الإقامة: الليالي القديمة تبقى بسعرها، والجديدة بسعر الشقة الحالي."""
from __future__ import annotations

import json
from decimal import Decimal

Q = Decimal("0.001")


def parse_stay_rate_slices(raw: str | None) -> list[tuple[int, Decimal]]:
    if not raw or not str(raw).strip():
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    parts: list[tuple[int, Decimal]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        try:
            nights = int(row.get("nights") or 0)
            rate = Decimal(str(row.get("rate") or 0)).quantize(Q)
        except (TypeError, ValueError, ArithmeticError):
            continue
        if nights > 0 and rate >= 0:
            parts.append((nights, rate))
    return parts


def dump_stay_rate_slices(parts: list[tuple[int, Decimal]]) -> str | None:
    clean = [(int(n), Decimal(str(r)).quantize(Q)) for n, r in parts if int(n) > 0]
    if not clean:
        return None
    return json.dumps(
        [{"nights": n, "rate": str(rate)} for n, rate in clean],
        ensure_ascii=False,
    )


def slices_total(parts: list[tuple[int, Decimal]]) -> Decimal:
    total = Decimal("0")
    for nights, rate in parts:
        total += (Decimal(nights) * rate).quantize(Q)
    return total.quantize(Q)


def expand_slices_to_night_rates(
    parts: list[tuple[int, Decimal]], total_nights: int
) -> list[Decimal]:
    """يفك الشرائح إلى قائمة سعر لكل ليلة بطول total_nights."""
    rates: list[Decimal] = []
    for nights, rate in parts:
        r = Decimal(str(rate)).quantize(Q)
        for _ in range(max(0, int(nights))):
            rates.append(r)
            if len(rates) >= total_nights:
                return rates[:total_nights]
    if not rates:
        return [Decimal("0")] * max(0, int(total_nights))
    last = rates[-1]
    while len(rates) < total_nights:
        rates.append(last)
    return rates[:total_nights]


def collapse_night_rates(rates: list[Decimal]) -> list[tuple[int, Decimal]]:
    """يدمج الليالي المتتالية بنفس السعر إلى شرائح (يحتفظ بليالي الصفر للحفاظ على الطول)."""
    parts: list[tuple[int, Decimal]] = []
    for raw in rates:
        rate = Decimal(str(raw)).quantize(Q)
        if parts and parts[-1][1] == rate:
            n, r = parts[-1]
            parts[-1] = (n + 1, r)
        else:
            parts.append((1, rate))
    return parts


def format_stay_rate_slices(parts: list[tuple[int, Decimal]]) -> str:
    return " + ".join(f"{nights} × {rate}" for nights, rate in parts if nights > 0)


def billed_nights(booking) -> int:
    """عدد الليالي المفوترة فعلياً (من الشرائح إن وُجدت، وإلا من فرق التواريخ)."""
    parts = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
    if parts:
        return sum(max(0, int(n)) for n, _ in parts)
    return max(0, int(getattr(booking, "nights", 0) or 0))


def calendar_nights(booking) -> int:
    """عدد ليالي الإقامة من التواريخ (وصول → مغادرة)، مستقل عن الشرائح."""
    return max(0, int(getattr(booking, "nights", 0) or 0))


def ensure_uniform_slice(booking) -> list[tuple[int, Decimal]]:
    """ليالٍ مسجّلة بلا شرائح: تُحفظ كشريحة واحدة بسعرها المحسوب أصلاً."""
    existing = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
    if existing:
        return existing
    # عند غياب الشرائح: ابنِ من إجمالي الإقامة ÷ الليالي المفوترة السابقة
    # لا تستخدم calendar nights بعد تمديد تاريخ بدون تسعير — ذلك يخفض سعر الليلة خطأً.
    nights = billed_nights(booking)
    if nights <= 0:
        nights = calendar_nights(booking)
    acc = Decimal(str(getattr(booking, "accommodation_total", 0) or 0)).quantize(Q)
    if nights <= 0 or acc <= 0:
        return []
    rate = (acc / Decimal(nights)).quantize(Q)
    if rate <= 0:
        return []
    return [(nights, rate)]


def write_stay_rate_slices(booking, parts: list[tuple[int, Decimal]]) -> Decimal:
    """يحفظ الشرائح والإجمالي. سعر الليلة المعروض هو سعر آخر شريحة، لا المتوسط."""
    cleaned = [(int(n), Decimal(str(r)).quantize(Q)) for n, r in parts if int(n) > 0]
    booking.stay_rate_slices = dump_stay_rate_slices(cleaned)
    total = slices_total(cleaned)
    booking.accommodation_total = total
    if cleaned:
        booking.nightly_rate = cleaned[-1][1]
    return total


def append_rate_slice(
    booking, *, nights: int, rate: Decimal
) -> list[tuple[int, Decimal]]:
    parts = ensure_uniform_slice(booking)
    add_n = int(nights)
    add_rate = Decimal(str(rate or 0)).quantize(Q)
    if add_n <= 0 or add_rate <= 0:
        return parts
    if parts and parts[-1][1] == add_rate:
        prev_n, prev_r = parts[-1]
        parts[-1] = (prev_n + add_n, prev_r)
    else:
        parts.append((add_n, add_rate))
    write_stay_rate_slices(booking, parts)
    return parts


def align_slices_to_calendar_nights(
    booking, *, nightly_rate: Decimal | None = None
) -> int:
    """إن تجاوزت ليالي التقويم الليالي المفوترة، أضف الفرق بنفس سعر الليلة.

    يعالج حالة شائعة: تمديد تاريخ المغادرة (أو تأخير مغادرة) دون تحديث الشرائح
    فيظهر «إقامة 4 ليلة» بمبلغ 3 ليال.
    يرجع عدد الليالي المُضافة.
    """
    cal = calendar_nights(booking)
    billed = billed_nights(booking)
    missing = cal - billed
    if missing <= 0:
        return 0
    rate = Decimal(str(nightly_rate or 0)).quantize(Q)
    if rate <= 0:
        rate = Decimal(str(getattr(booking, "nightly_rate", 0) or 0)).quantize(Q)
    if rate <= 0 and billed > 0:
        acc = Decimal(str(getattr(booking, "accommodation_total", 0) or 0)).quantize(Q)
        if acc > 0:
            rate = (acc / Decimal(billed)).quantize(Q)
    if rate <= 0:
        return 0
    before = billed_nights(booking)
    append_rate_slice(booking, nights=missing, rate=rate)
    after = billed_nights(booking)
    return max(0, after - before)


def rewrite_slices_to_priced_calendar(booking) -> None:
    """بعد إعادة تسعير كاملة: الشرائح تتبع ليالي التقويم وإجمالي الإقامة الحالي.

    تصحيح التواريخ كان يحدّث المبلغ ويترك شرائح الليالي القديمة، ثم التمديد
    يعيد كتابة الإجمالي من تلك الشرائح فيُحسب ليالٍ أُلغيت.
    """
    nights = calendar_nights(booking)
    total = Decimal(str(getattr(booking, "accommodation_total", 0) or 0)).quantize(Q)
    if nights <= 0:
        if total <= 0:
            booking.stay_rate_slices = None
        return
    rate = Decimal(str(getattr(booking, "nightly_rate", 0) or 0)).quantize(Q)
    slice_total = (Decimal(nights) * rate).quantize(Q) if rate > 0 else Decimal("0")
    if rate <= 0 or abs(slice_total - total) > Decimal("0.002"):
        rate = (total / Decimal(nights)).quantize(Q) if total > 0 else Decimal("0")
    if rate <= 0 and total <= 0:
        booking.stay_rate_slices = None
        return
    booking.stay_rate_slices = dump_stay_rate_slices([(nights, rate)])


def trim_slices_to_nights(booking, keep_nights: int) -> Decimal | None:
    """يحذف الليالي من آخر الشرائح. يرجع None إن لم تكن هناك شرائح."""
    parts = parse_stay_rate_slices(getattr(booking, "stay_rate_slices", None))
    if not parts:
        return None
    keep = max(0, int(keep_nights))
    kept: list[tuple[int, Decimal]] = []
    left = keep
    for nights, rate in parts:
        if left <= 0:
            break
        take = min(nights, left)
        if take > 0:
            kept.append((take, rate))
        left -= take
    return write_stay_rate_slices(booking, kept)

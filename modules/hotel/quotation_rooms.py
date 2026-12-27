"""أسطر شقق عرض السعر — تحليل الملاحظات وتخصيص الشقق عند التحويل."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from modules.hotel.availability import available_rooms_for_type
from modules.hotel.models import HotelRoom

_QUOTE_LINE_RE = re.compile(
    r"^(?P<label>.+?)\s+[×x]\s+(?P<qty>\d+)\s+[—\-]\s+(?P<rate>[\d.,]+)\s+د\.ل/ليلة\s+[×x]\s+(?P<nights>\d+)\s+ليلة\s+=\s+(?P<total>[\d.,]+)\s+د\.ل\s*$"
)
_ROOM_NUM_RE = re.compile(r"#\s*([0-9A-Za-z\-]+)")


def _money_dec(raw: Any) -> Decimal:
    text = str(raw or "0").replace(",", "").strip()
    try:
        return Decimal(text).quantize(Decimal("0.001"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.000")


def room_number_from_label(label: str) -> str | None:
    m = _ROOM_NUM_RE.search(label or "")
    if m:
        return m.group(1).strip()
    return None


def parse_quotation_offer_lines(booking) -> list[dict]:
    """أسطر «شقق العرض» من ملاحظات العرض (label/qty/rate/nights/total[/room_number])."""
    notes = (getattr(booking, "quotation_notes", None) or "").replace("\r\n", "\n").strip()
    lines: list[dict] = []
    if not notes.startswith("شقق العرض:"):
        return lines
    in_block = True
    for raw in notes.splitlines():
        line = raw.strip()
        if line == "شقق العرض:":
            in_block = True
            continue
        if not in_block:
            continue
        if not line:
            break
        match = _QUOTE_LINE_RE.match(line)
        if not match:
            break
        label = match.group("label").strip()
        lines.append(
            {
                "label": label,
                "qty": max(1, int(match.group("qty"))),
                "rate": _money_dec(match.group("rate")),
                "nights": max(1, int(match.group("nights"))),
                "total": _money_dec(match.group("total")),
                "room_number": room_number_from_label(label),
            }
        )
    return lines


def offer_room_units_needed(lines: list[dict]) -> int:
    return sum(max(1, int(ln.get("qty") or 1)) for ln in lines)


def normalize_offer_lines_for_allocation(lines: list[dict]) -> list[dict]:
    """إن وُجدت أسطر لشقق مرقّمة مختلفة و«العدد»>1 لكل سطر، غالباً المقصود شقة واحدة لكل سطر.

    نموذج العرض يسمح بعدد من نفس النوع؛ لكن اختيار 5 أرقام مختلفة مع عدد=3
    يُفسَّر عملياً كخمس شقق (واحدة لكل رقم) وليس 15.
    """
    if len(lines) < 2:
        return list(lines)
    nums = [str(ln.get("room_number") or "").strip() for ln in lines]
    if not all(nums) or len(set(nums)) != len(lines):
        return list(lines)
    if offer_room_units_needed(lines) <= len(lines):
        return list(lines)
    return [{**ln, "qty": 1} for ln in lines]


def find_room_by_number(db: Session, number: str | None) -> HotelRoom | None:
    if not number:
        return None
    needle = str(number).strip()
    if not needle:
        return None
    room = db.scalar(
        select(HotelRoom).where(HotelRoom.number == needle, HotelRoom.is_active.is_(True))
    )
    if room is not None:
        return room
    # تطابق بلا أصفار بادئة
    rooms = list(db.scalars(select(HotelRoom).where(HotelRoom.is_active.is_(True))).all())
    for r in rooms:
        if str(r.number or "").lstrip("0") == needle.lstrip("0"):
            return r
    return None


def _room_free_with_excludes(
    db: Session,
    room: HotelRoom,
    *,
    check_in,
    check_out,
    check_in_time: str | None,
    check_out_time: str | None,
    exclude_booking_ids: set[int],
) -> bool:
    """True إن كانت الشقة حرة أو التعارض فقط مع حجوزات المجموعة المستثناة."""
    from modules.hotel.availability import first_room_conflict

    if not room.is_active:
        return False
    conflict = first_room_conflict(
        db,
        room_id=int(room.id),
        check_in=check_in,
        check_out=check_out,
        exclude_booking_id=None,
        check_in_time=check_in_time,
        check_out_time=check_out_time,
    )
    if conflict is None:
        return True
    return int(getattr(conflict, "id", 0) or 0) in exclude_booking_ids


def allocate_rooms_for_offer_lines(
    db: Session,
    lines: list[dict],
    *,
    check_in,
    check_out,
    check_in_time: str | None = None,
    check_out_time: str | None = None,
    preferred_first_room_id: int | None = None,
    exclude_booking_ids: set[int] | None = None,
    already_assigned_room_ids: set[int] | None = None,
) -> list[dict]:
    """يخصّص شققاً فعلية لكل وحدة في أسطر العرض.

    لكل سطر: الشقة المذكورة أولاً ثم شقق من نفس النوع حتى اكتمال العدد.
    يُرجع [{room, rate, label}, ...] بترتيب التخصيص.
    """
    exclude_booking_ids = set(exclude_booking_ids or ())
    taken: set[int] = set(already_assigned_room_ids or ())
    allocated: list[dict] = []
    lines = normalize_offer_lines_for_allocation(lines)

    def try_take(room: HotelRoom | None, rate: Decimal, label: str) -> bool:
        if room is None or int(room.id) in taken:
            return False
        if not _room_free_with_excludes(
            db,
            room,
            check_in=check_in,
            check_out=check_out,
            check_in_time=check_in_time,
            check_out_time=check_out_time,
            exclude_booking_ids=exclude_booking_ids,
        ):
            return False
        taken.add(int(room.id))
        allocated.append({"room": room, "rate": rate, "label": label})
        return True

    # إن وُجدت شقة مفضّلة على الحجز الحالي ضعها أولاً مع أول سطر
    preferred = (
        db.get(HotelRoom, int(preferred_first_room_id))
        if preferred_first_room_id
        else None
    )

    for idx, line in enumerate(lines):
        qty = max(1, int(line.get("qty") or 1))
        rate = _money_dec(line.get("rate"))
        label = str(line.get("label") or "شقة")
        named = find_room_by_number(db, line.get("room_number"))
        seed = named
        if idx == 0 and preferred is not None and preferred.is_active:
            # إن كانت المفضّلة من نفس نوع الشقة المذكورة (أو لا يوجد مذكور) نبدأ بها
            if named is None or int(preferred.room_type_id or 0) == int(
                named.room_type_id or 0
            ):
                seed = preferred

        got = 0
        # شقة مذكورة ومسجّلة مسبقاً في المجموعة = هذا السطر مُغطّى جزئياً
        if named is not None and int(named.id) in taken:
            got = 1
        elif try_take(seed, rate if rate > 0 else _fallback_rate(seed), label):
            got = 1

        type_id = None
        if named is not None and named.room_type_id:
            type_id = int(named.room_type_id)
        elif seed is not None and seed.room_type_id:
            type_id = int(seed.room_type_id)

        if got < qty and type_id:
            candidates = available_rooms_for_type(
                db,
                room_type_id=type_id,
                check_in=check_in,
                check_out=check_out,
                exclude_booking_id=(
                    next(iter(exclude_booking_ids)) if len(exclude_booking_ids) == 1 else None
                ),
                check_in_time=check_in_time,
                check_out_time=check_out_time,
            )
            # رتّب: الشقة المسماة أولاً ثم الباقي
            ordered = []
            if named is not None:
                ordered.extend([r for r in candidates if int(r.id) == int(named.id)])
            ordered.extend(
                [r for r in candidates if named is None or int(r.id) != int(named.id)]
            )
            for room in ordered:
                if got >= qty:
                    break
                if try_take(room, rate if rate > 0 else _fallback_rate(room), label):
                    got += 1

        if got < qty:
            need = offer_room_units_needed(lines)
            have = len(allocated)
            raise ValueError(
                f"تعذّر توفير شقق العرض: مطلوب {need} شقة، توفّر منها {have} فقط "
                f"(ناقص {qty - got} من «{label}»). عدّل التواريخ أو حرّر شققاً ثم أعد المحاولة."
            )

    return allocated


def _fallback_rate(room: HotelRoom | None) -> Decimal:
    if room is None:
        return Decimal("0")
    override = getattr(room, "nightly_price", None)
    if override is not None and Decimal(str(override or 0)) > 0:
        return Decimal(str(override)).quantize(Decimal("0.001"))
    rt = getattr(room, "room_type", None)
    if rt is not None:
        return Decimal(str(rt.base_price or 0)).quantize(Decimal("0.001"))
    return Decimal("0")


def quotation_group_tag(reference: str) -> str:
    ref = (reference or "").strip()
    return f"مجموعة_عرض:{ref}"


def booking_has_quotation_group(booking, reference: str) -> bool:
    tag = quotation_group_tag(reference)
    notes = (getattr(booking, "internal_notes", None) or "") + "\n" + (
        getattr(booking, "quotation_notes", None) or ""
    )
    return tag in notes


_GROUP_REF_RE = re.compile(r"مجموعة_عرض:([A-Za-z0-9\-]+)")


def quotation_group_reference(booking) -> str | None:
    """مرجع العرض الأساسي لمجموعة الحجوزات المحوّلة."""
    notes = (getattr(booking, "internal_notes", None) or "") + "\n" + (
        getattr(booking, "quotation_notes", None) or ""
    )
    m = _GROUP_REF_RE.search(notes)
    if m:
        return m.group(1).strip()
    # العرض الأساسي نفسه إن وُجدت أسطر شقق
    if parse_quotation_offer_lines(booking):
        return (getattr(booking, "reference", None) or "").strip() or None
    return None


def list_quotation_group_bookings(db: Session, booking) -> list:
    """كل حجوزات المجموعة المرتبطة بنفس عرض التحويل (بما فيها الأساسي)."""
    from modules.hotel.booking_models import HotelBooking, RecordKind

    ref = quotation_group_reference(booking)
    if not ref:
        return [booking]
    tag = quotation_group_tag(ref)
    rows = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.record_kind == RecordKind.BOOKING,
                or_(
                    HotelBooking.reference == ref,
                    HotelBooking.internal_notes.contains(tag),
                    HotelBooking.quotation_notes.contains(f"من عرض {ref}"),
                ),
            )
        ).all()
    )
    by_id = {int(b.id): b for b in rows}
    if getattr(booking, "id", None) is not None:
        by_id[int(booking.id)] = booking
    return sorted(
        by_id.values(),
        key=lambda b: (b.check_in or date.min, int(b.id)),
    )

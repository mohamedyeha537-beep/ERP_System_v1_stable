"""إصلاح ربط فواتير المطعم على الحجز — فصل/إلغاء إداري."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.hotel.booking_models import HotelBooking
from modules.hotel.models import RoomCharge
from modules.payments.service import sum_sale_payments
from modules.sales.models import Sale, SaleContext, SaleStatus
from modules.sales.service import SalesError, load_sale_with_lines


class RoomChargeAdminError(SalesError):
    pass


def user_can_fix_room_invoice(user) -> bool:
    """كاشير (بيع/قيد شقة) أو استقبال (عرض/إدارة حجز) أو أدمن."""
    from modules.authz.permissions import (
        HOTEL_BOOKING_MANAGE,
        HOTEL_BOOKING_VIEW,
        HOTEL_CHARGE,
        SALES_CREATE,
    )
    from modules.authz.service import user_has_permission
    from modules.platform.business_domain import is_system_admin

    if user is None:
        return False
    if is_system_admin(user):
        return True
    return bool(
        user_has_permission(user, HOTEL_CHARGE)
        or user_has_permission(user, HOTEL_BOOKING_MANAGE)
        or user_has_permission(user, HOTEL_BOOKING_VIEW)
        or user_has_permission(user, SALES_CREATE)
    )


def resolve_open_room_charge_for_sale(
    db: Session, *, sale_id: int, booking_id: int | None = None
) -> RoomCharge | None:
    """قيد شقة مفتوح لفاتورة مطعم — للنقل/الحذف من الكشف أو نقطة البيع."""
    q = (
        select(RoomCharge)
        .where(
            RoomCharge.sale_id == int(sale_id),
            RoomCharge.is_settled.is_(False),
        )
        .options(selectinload(RoomCharge.sale))
        .order_by(RoomCharge.id.desc())
        .limit(1)
    )
    if booking_id is not None:
        q = q.where(RoomCharge.booking_id == int(booking_id))
    return db.scalar(q)


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def stay_window_for_booking(booking: HotelBooking) -> tuple[datetime, datetime]:
    """نافذة الإقامة: من يوم الوصول حتى نهاية يوم المغادرة.

    إن بقي النزيل CHECKED_IN بعد تاريخ المغادرة المجدول، تُمدَّد النهاية حتى
    نهاية اليوم الحالي فقط — دون لصق فواتير أيام لاحقة/نزيل تالٍ.
    """
    ci = booking.check_in or date.today()
    co = booking.check_out or ci
    if co < ci:
        co = ci
    start = datetime.combine(ci, time.min).replace(tzinfo=timezone.utc)
    end = datetime.combine(co, time.max).replace(tzinfo=timezone.utc)
    try:
        from modules.hotel.booking_models import BookingStatus

        if getattr(booking, "booking_status", None) == BookingStatus.CHECKED_IN:
            today_end = datetime.combine(date.today(), time.max).replace(
                tzinfo=timezone.utc
            )
            if today_end > end:
                end = today_end
    except Exception:  # noqa: BLE001
        pass
    return start, end


def charge_event_at(rc: RoomCharge) -> datetime | None:
    sale = rc.sale
    if sale is not None and getattr(sale, "created_at", None):
        return _aware(sale.created_at)
    if rc.created_at:
        return _aware(rc.created_at)
    return None


def sale_event_at(sale: Sale | None) -> datetime | None:
    if sale is None:
        return None
    at = getattr(sale, "created_at", None)
    return _aware(at) if at is not None else None


def datetime_in_stay_window(at: datetime | None, booking: HotelBooking) -> bool:
    """هل اللحظة ضمن فترة إقامة الحجز الحالي؟"""
    if at is None:
        return False
    at = _aware(at)
    start, end = stay_window_for_booking(booking)
    checked = getattr(booking, "checked_in_at", None)
    created = getattr(booking, "created_at", None)
    status = getattr(booking, "booking_status", None)
    status_val = str(getattr(status, "value", status) or "")
    if (
        status_val == "CHECKED_IN"
        and checked is not None
        and _aware(checked) < start
    ):
        start = _aware(checked)
    else:
        anchor = checked or created
        if anchor is not None:
            start = max(start, _aware(anchor))
    # فاتورة أقدم من إنشاء الحجز بساعة فأكثر — ليست لهذا الحجز
    b_created = getattr(booking, "created_at", None)
    if b_created is not None and at < _aware(b_created) - timedelta(hours=1):
        return False
    return start <= at <= end


def sale_in_stay_window(sale: Sale | None, booking: HotelBooking) -> bool:
    return datetime_in_stay_window(sale_event_at(sale), booking)


def charge_in_stay_window(rc: RoomCharge, booking: HotelBooking) -> bool:
    """هل تاريخ الفاتورة ضمن فترة إقامة هذا الحجز؟

    نفضّل وقت التسكين الفعلي (أو إنشاء الحجز) على منتصف ليل يوم الوصول حتى لا
    تُلصق عشرات فواتير نزلاء سابقين / ربط جماعي خاطئ بحساب النزيل الحالي.
    """
    return datetime_in_stay_window(charge_event_at(rc), booking)

# وسم ثابت يُضاف دائماً عند الفصل — يجب أن يبقى ضمن القائمة أدناه
DETACH_NOTE_MARKER = "فصل عن الحجز"

_DETACH_NOTE_MARKERS = (
    DETACH_NOTE_MARKER,
    "فصل إداري",
    "إصلاح تلقائي",
    "فُصل الربط",
    "فصل كل وجبات",
    "فصل فواتير مطعم",
    "عكس فاتورة",
    "عكس / فصل",
)


def room_charge_was_explicitly_detached(rc: RoomCharge) -> bool:
    """فواتير فُصلت يدوياً/بإصلاح — لا تُعاد لربطها تلقائياً بالحجز."""
    note = (getattr(rc, "note", None) or "").strip()
    if not note:
        return False
    return any(m in note for m in _DETACH_NOTE_MARKERS)


def _ensure_detach_note(rc: RoomCharge, reason: str) -> None:
    """يضمن وجود وسم الفصل المعتمد حتى لا يُعاد auto_link ويبقى الدين."""
    prev = (rc.note or "").strip()
    reason = (reason or "").strip()
    parts: list[str] = []
    if prev:
        parts.append(prev)
    if reason and reason not in prev:
        parts.append(reason)
    joined = " | ".join(parts) if parts else DETACH_NOTE_MARKER
    if DETACH_NOTE_MARKER not in joined:
        joined = f"{joined} | {DETACH_NOTE_MARKER}".strip(" |")
    rc.note = joined


def is_stale_room_charge(rc: RoomCharge, booking: HotelBooking) -> bool:
    """فاتورة مربوطة بالحجز لكن تاريخها قبل الوصول (أو بعد نافذة الإقامة)."""
    if rc.booking_id is None and int(rc.room_id or 0) != int(booking.room_id or 0):
        return False
    return not charge_in_stay_window(rc, booking)


def list_stale_room_charges_for_booking(
    db: Session, booking_id: int
) -> list[RoomCharge]:
    booking = db.get(HotelBooking, booking_id)
    if booking is None:
        return []
    rows = list(
        db.scalars(
            select(RoomCharge)
            .where(RoomCharge.booking_id == int(booking_id))
            .options(selectinload(RoomCharge.sale))
        ).all()
    )
    return [rc for rc in rows if is_stale_room_charge(rc, booking)]


def detach_room_charge_from_booking(
    db: Session,
    *,
    charge_id: int,
    booking_id: int,
    user_id: int | None = None,
    reason: str = "",
    allow_settled: bool = False,
) -> RoomCharge:
    """يفصل فاتورة مطعم عن الحجز دون إلغاء البيع — تبقى على الشقة للتسوية.

    allow_settled: لفصل فاتورة مسوّاة عن الحجز خطأً (تبقى مسوّاة؛ يُزال الربط فقط).
    """
    rc = db.get(RoomCharge, int(charge_id), options=(selectinload(RoomCharge.sale),))
    if rc is None:
        raise RoomChargeAdminError("قيد الشقة غير موجود.")
    if int(rc.booking_id or 0) != int(booking_id):
        raise RoomChargeAdminError("هذه الفاتورة غير مربوطة بهذا الحجز.")
    if rc.is_settled and not allow_settled:
        raise RoomChargeAdminError("لا يمكن فصل فاتورة مسوّاة — راجع المحاسبة.")

    was_settled = bool(rc.is_settled)
    rc.booking_id = None
    sale = rc.sale
    if sale is not None and int(getattr(sale, "booking_id", 0) or 0) == int(booking_id):
        sale.booking_id = None

    note = (reason or "فصل إداري عن الحجز").strip()
    if was_settled and "مسوّاة" not in note:
        note = f"{note} (كانت مسوّاة — فُصل الربط فقط)"
    _ensure_detach_note(rc, note)

    db.flush()
    _unlink_booking_services_for_sale(db, booking_id=booking_id, sale_id=int(rc.sale_id))
    try:
        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    _recalc_booking_payments(db, booking_id)
    try:
        from modules.hotel.booking_debts import sync_open_debts_with_folio

        sync_open_debts_with_folio(db, int(booking_id), user_id=user_id)
    except Exception:  # noqa: BLE001
        pass
    _audit(
        db,
        booking_id=booking_id,
        user_id=user_id,
        action="detach_room_charge",
        detail=f"فصل فاتورة #{rc.sale_id}{' مسوّاة' if was_settled else ''} — {note}",
    )
    return rc


def detach_pos_sale_from_booking(
    db: Session,
    *,
    booking_id: int,
    sale_id: int,
    user_id: int | None = None,
    reason: str = "فصل فاتورة مطعم عن الحجز",
) -> bool:
    """يفصل فاتورة مطعم عن الحجز عبر أي مسار ربط (قيد شقة / Sale.booking_id / خدمة)."""
    from modules.sales.models import Sale

    changed = False
    reason = (reason or "فصل فاتورة مطعم عن الحجز").strip()
    if DETACH_NOTE_MARKER not in reason:
        reason = f"{reason} — {DETACH_NOTE_MARKER}"

    sale = db.get(Sale, int(sale_id))
    if sale is not None and int(getattr(sale, "booking_id", 0) or 0) == int(booking_id):
        sale.booking_id = None
        changed = True

    # كل قيود الشقة لنفس الفاتورة (قد يوجد أكثر من صف نادرًا)
    charges = list(
        db.scalars(
            select(RoomCharge)
            .where(RoomCharge.sale_id == int(sale_id))
            .options(selectinload(RoomCharge.sale))
        ).all()
    )
    for rc in charges:
        if int(rc.booking_id or 0) == int(booking_id):
            detach_room_charge_from_booking(
                db,
                charge_id=int(rc.id),
                booking_id=int(booking_id),
                user_id=user_id,
                reason=reason,
                allow_settled=True,
            )
            changed = True
            continue
        # بلا حجز أو حجز آخر — وسّم لمنع auto_link أثناء إقامة هذا الحجز
        if int(rc.booking_id or 0) == 0 or not room_charge_was_explicitly_detached(rc):
            if int(rc.booking_id or 0) == int(booking_id):
                rc.booking_id = None
            _ensure_detach_note(rc, reason)
            # امنع إعادة ربط البيع بهذا الحجز
            if sale is not None and int(getattr(sale, "booking_id", 0) or 0) == int(
                booking_id
            ):
                sale.booking_id = None
            changed = True
            db.flush()

    n_svc = _unlink_booking_services_for_sale(
        db, booking_id=int(booking_id), sale_id=int(sale_id)
    )
    if n_svc:
        changed = True

    if changed:
        try:
            from modules.hotel.folio import clear_folio_cache

            clear_folio_cache(db)
        except Exception:  # noqa: BLE001
            pass
        _recalc_booking_payments(db, int(booking_id))
        try:
            from modules.hotel.booking_debts import sync_open_debts_with_folio

            sync_open_debts_with_folio(
                db, int(booking_id), user_id=user_id
            )
        except Exception:  # noqa: BLE001
            pass
    return changed


def list_pos_sale_ids_on_booking(db: Session, booking_id: int) -> list[int]:
    """كل أرقام فواتير المطعم الظاهرة على الحجز (قيد شقة + بيع مربوط + خدمات).

    يستثني الإفطار المشمول والمغسلة — ليست لتسوية/فصل وجبات المطعم.
    """
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast
    from modules.hotel.folio import list_open_room_charges_for_booking
    from modules.hotel.laundry_service import sale_is_hotel_laundry
    from modules.refunds.service import sale_outstanding_total
    from modules.sales.models import Sale, SaleStatus

    ids: set[int] = set()
    for rc in list_open_room_charges_for_booking(db, int(booking_id), auto_link=False):
        if not rc.sale_id:
            continue
        sale = rc.sale or db.get(Sale, int(rc.sale_id))
        if sale is not None and (
            sale_is_hotel_breakfast(db, sale) or sale_is_hotel_laundry(db, sale)
        ):
            continue
        ids.add(int(rc.sale_id))
    for rc in db.scalars(
        select(RoomCharge).where(RoomCharge.booking_id == int(booking_id))
    ).all():
        if not rc.sale_id:
            continue
        sale = rc.sale or db.get(Sale, int(rc.sale_id))
        if sale is not None and (
            sale_is_hotel_breakfast(db, sale) or sale_is_hotel_laundry(db, sale)
        ):
            continue
        ids.add(int(rc.sale_id))
    try:
        for sid in db.scalars(
            select(Sale.id).where(
                Sale.booking_id == int(booking_id),
                Sale.status == SaleStatus.COMPLETED,
            )
        ).all():
            ids.add(int(sid))
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
    for sid in list(ids):
        try:
            sale = db.get(Sale, sid)
            if sale is not None and (
                sale_is_hotel_breakfast(db, sale) or sale_is_hotel_laundry(db, sale)
            ):
                ids.discard(sid)
                continue
            if sale_outstanding_total(db, sid) <= 0 and not db.scalar(
                select(RoomCharge.id).where(
                    RoomCharge.sale_id == sid,
                    RoomCharge.booking_id == int(booking_id),
                )
            ):
                # خالص وغير مربوط بقيد — لا حاجة لعرضه في أدوات الفصل
                pass
        except Exception:  # noqa: BLE001
            continue
    # خدمات POS المسجّلة على الحجز (بدون مغسلة)
    try:
        from modules.hotel.booking_models import HotelBookingService

        for sid in db.scalars(
            select(HotelBookingService.sale_id).where(
                HotelBookingService.booking_id == int(booking_id),
                HotelBookingService.sale_id.is_not(None),
            )
        ).all():
            if not sid:
                continue
            sale = db.get(Sale, int(sid))
            if sale is not None and (
                sale_is_hotel_breakfast(db, sale) or sale_is_hotel_laundry(db, sale)
            ):
                continue
            ids.add(int(sid))
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
    return sorted(ids, reverse=True)


def detach_selected_pos_sales_from_booking(
    db: Session,
    booking_id: int,
    sale_ids: list[int],
    *,
    user_id: int | None = None,
) -> int:
    n = 0
    for sid in sale_ids:
        try:
            if detach_pos_sale_from_booking(
                db,
                booking_id=int(booking_id),
                sale_id=int(sid),
                user_id=user_id,
                reason="فصل فواتير مطعم محددة — فصل عن الحجز",
            ):
                n += 1
        except Exception:  # noqa: BLE001
            continue
    if n > 0:
        try:
            from modules.hotel.folio import clear_folio_cache

            clear_folio_cache(db)
        except Exception:  # noqa: BLE001
            pass
        _recalc_booking_payments(db, int(booking_id))
        try:
            from modules.hotel.booking_debts import sync_open_debts_with_folio

            sync_open_debts_with_folio(db, int(booking_id), user_id=user_id)
        except Exception:  # noqa: BLE001
            pass
        _audit(
            db,
            booking_id=int(booking_id),
            user_id=user_id,
            action="detach_selected_pos",
            detail=f"فصل {n} فاتورة مطعم محددة عن الحجز",
        )
    return n


def detach_all_open_pos_charges_for_booking(
    db: Session,
    booking_id: int,
    *,
    user_id: int | None = None,
) -> int:
    """يفصل كل فواتير المطعم الظاهرة على الحجز (قيد شقة + Sale.booking_id + خدمات)."""
    sale_ids = list_pos_sale_ids_on_booking(db, int(booking_id))
    n = detach_selected_pos_sales_from_booking(
        db,
        int(booking_id),
        sale_ids,
        user_id=user_id,
    )
    # أيضاً وسّم أي قيد مفتوح على الشقة ضمن الإقامة بلا بيع في القائمة
    from modules.hotel.folio import list_open_room_charges_for_booking

    for rc in list_open_room_charges_for_booking(db, int(booking_id), auto_link=False):
        if room_charge_was_explicitly_detached(rc):
            continue
        if int(rc.booking_id or 0) == int(booking_id):
            continue
        if rc.is_settled:
            continue
        prev = (rc.note or "").strip()
        mark = "فصل كل وجبات المطعم عن الحجز (استبعاد من الإقامة الحالية)"
        if mark not in prev:
            rc.note = f"{prev} | {mark}".strip(" |") if prev else mark
            db.flush()
            n += 1
    if n > 0:
        _recalc_booking_payments(db, int(booking_id))
        _audit(
            db,
            booking_id=int(booking_id),
            user_id=user_id,
            action="detach_all_pos_charges",
            detail=f"فصل {n} فاتورة مطعم عن الحجز (شامل الأيتام)",
        )
    return n


def clear_all_open_room_settlements(
    db: Session,
    *,
    user_id: int | None = None,
    restore_inventory: bool = True,
) -> dict[str, int]:
    """تصفير قائمة تسوية الشقق بسرعة (مسار جماعي للإنتاج).

    يلغي الفواتير غير المدفوعة ويُقفل قيود الشقة. إرجاع المخزون اختياري وبطيء —
    على الإنتاج يُفضَّل تعطيله إن كان الهدف إفراغ قائمة التسوية فقط.
    """
    from datetime import datetime, timezone

    from sqlalchemy import func, update

    from modules.payments.models import SalePayment
    from modules.sales.models import Sale, SaleStatus

    rows = list(
        db.scalars(
            select(RoomCharge)
            .where(RoomCharge.is_settled.is_(False))
            .order_by(RoomCharge.id.asc())
        ).all()
    )
    open_before = len(rows)
    if open_before == 0:
        return {
            "open_before": 0,
            "voided": 0,
            "closed_paid": 0,
            "skipped": 0,
            "restore_inventory": 1 if restore_inventory else 0,
        }

    sale_ids = [int(r.sale_id) for r in rows]
    paid_map: dict[int, Decimal] = {}
    if sale_ids:
        for sid, amt in db.execute(
            select(
                SalePayment.sale_id,
                func.coalesce(func.sum(SalePayment.amount), 0),
            )
            .where(SalePayment.sale_id.in_(sale_ids))
            .group_by(SalePayment.sale_id)
        ).all():
            paid_map[int(sid)] = Decimal(str(amt or 0))

    unpaid_charge_ids: list[int] = []
    unpaid_sale_ids: list[int] = []
    paid_charge_ids: list[int] = []
    booking_ids: set[int] = set()
    for rc in rows:
        sid = int(rc.sale_id)
        paid = paid_map.get(sid, Decimal("0"))
        if rc.booking_id:
            booking_ids.add(int(rc.booking_id))
        if paid > Decimal("0.001"):
            paid_charge_ids.append(int(rc.id))
        else:
            unpaid_charge_ids.append(int(rc.id))
            unpaid_sale_ids.append(sid)

    reason = "تصفير تسوية إداري"
    if not restore_inventory:
        reason += " (بدون إرجاع مخزون)"
    now = datetime.now(timezone.utc)
    note_suffix = f" | {reason} | {DETACH_NOTE_MARKER}"
    first_error = ""
    inventory_restored = 0

    # إرجاع مخزون (بطيء) — دفعات صغيرة مع commit حتى لا يضيع التقدم عند انقطاع الطلب
    if restore_inventory and unpaid_sale_ids:
        from modules.sales.void_service import _restore_inventory_for_void

        chunk = 15
        for i in range(0, len(unpaid_sale_ids), chunk):
            part = unpaid_sale_ids[i : i + chunk]
            for sid in part:
                try:
                    sale = load_sale_with_lines(db, int(sid))
                    if sale is None or sale.status == SaleStatus.CANCELLED:
                        continue
                    void_items = [
                        (ln, Decimal(str(ln.quantity or 0)))
                        for ln in list(sale.lines or [])
                        if Decimal(str(ln.quantity or 0)) > 0
                    ]
                    if void_items:
                        _restore_inventory_for_void(
                            db,
                            sale_id=int(sid),
                            items=void_items,
                            user_id=user_id,
                            note=f"تصفير تسوية إداري فاتورة #{sid}"[:500],
                        )
                        inventory_restored += 1
                except Exception as exc:  # noqa: BLE001
                    try:
                        db.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    if not first_error:
                        first_error = f"مخزون #{sid}: {exc}"[:240]
                    continue
            try:
                db.commit()
            except Exception as exc:  # noqa: BLE001
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
                if not first_error:
                    first_error = f"commit مخزون: {exc}"[:240]

    # إلغاء المبيعات غير المدفوعة دفعة واحدة
    voided = 0
    if unpaid_sale_ids:
        uniq_sales = sorted(set(unpaid_sale_ids))
        for i in range(0, len(uniq_sales), 400):
            part = uniq_sales[i : i + 400]
            db.execute(
                update(Sale)
                .where(Sale.id.in_(part))
                .values(status=SaleStatus.CANCELLED, booking_id=None)
            )
        voided = len(unpaid_charge_ids)

    # قفل كل القيود المفتوحة (مدفوعة جزئياً أو ملغاة)
    all_charge_ids = unpaid_charge_ids + paid_charge_ids
    closed_paid = len(paid_charge_ids)
    for i in range(0, len(all_charge_ids), 400):
        part = all_charge_ids[i : i + 400]
        charges = list(
            db.scalars(select(RoomCharge).where(RoomCharge.id.in_(part))).all()
        )
        for rc in charges:
            prev = (rc.note or "").strip()
            tag = note_suffix
            if int(rc.id) in paid_charge_ids and "(مدفوع مسبقاً)" not in prev:
                tag = f" | {reason} (مدفوع مسبقاً) | {DETACH_NOTE_MARKER}"
            rc.is_settled = True
            rc.settled_at = now
            rc.settled_by_id = user_id
            rc.booking_id = None
            if DETACH_NOTE_MARKER not in prev:
                rc.note = f"{prev}{tag}".strip(" |")
        db.flush()

    # فك خدمات الحجز المرتبطة بنفس فواتير المطعم
    if unpaid_sale_ids:
        try:
            from modules.hotel.booking_models import HotelBookingService

            for i in range(0, len(unpaid_sale_ids), 400):
                part = unpaid_sale_ids[i : i + 400]
                svcs = list(
                    db.scalars(
                        select(HotelBookingService).where(
                            HotelBookingService.sale_id.in_(part)
                        )
                    ).all()
                )
                for svc in svcs:
                    db.delete(svc)
            db.flush()
        except Exception:  # noqa: BLE001
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass

    for bid in booking_ids:
        try:
            _recalc_booking_payments(db, int(bid))
        except Exception:  # noqa: BLE001
            continue

    try:
        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass

    # تصفير/فصل وجبات قد يصفّر الفوليو دون collect_debt — طابق ذمم المغادرة
    if booking_ids:
        try:
            from modules.hotel.booking_debts import sync_open_debts_with_folio

            for bid in booking_ids:
                try:
                    sync_open_debts_with_folio(db, int(bid), user_id=user_id)
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass

    out: dict[str, int | str] = {
        "open_before": open_before,
        "voided": voided,
        "closed_paid": closed_paid,
        "skipped": 0,
        "restore_inventory": 1 if restore_inventory else 0,
        "inventory_restored": inventory_restored,
    }
    if first_error:
        out["first_error"] = first_error
    return out  # type: ignore[return-value]


def repair_stale_room_charges_for_booking(
    db: Session,
    booking_id: int,
    *,
    user_id: int | None = None,
) -> int:
    """يفصل كل فواتير المطعم المربوطة بالحجز وتاريخها خارج فترة الإقامة.

    يشمل المسوّاة: يُزال ربطها بالحجز فقط (لا تُلغى التسوية المحاسبية).
    لا يتوقف عند أول خطأ — يكمل باقي الفواتير.
    """
    stale = list_stale_room_charges_for_booking(db, booking_id)
    n = 0
    last_err: Exception | None = None
    for rc in stale:
        try:
            detach_room_charge_from_booking(
                db,
                charge_id=int(rc.id),
                booking_id=int(booking_id),
                user_id=user_id,
                reason="إصلاح تلقائي — تاريخ خارج الإقامة",
                allow_settled=True,
            )
            n += 1
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    if n == 0 and last_err is not None and stale:
        raise last_err
    return n


def admin_void_open_room_charge(
    db: Session,
    *,
    charge_id: int,
    room_id: int,
    user_id: int | None,
    reason: str,
    restore_inventory: bool = True,
) -> RoomCharge:
    """إلغاء فاتورة مفتوحة على الشقة (صفحة التسوية) — بدون ربط بحجز."""
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise RoomChargeAdminError("اذكر سبب الإلغاء (3 أحرف على الأقل).")
    rc = db.get(RoomCharge, int(charge_id), options=(selectinload(RoomCharge.sale),))
    if rc is None:
        raise RoomChargeAdminError("قيد الشقة غير موجود.")
    if int(rc.room_id or 0) != int(room_id):
        raise RoomChargeAdminError("هذه الفاتورة لا تخص هذه الشقة.")
    if rc.is_settled:
        raise RoomChargeAdminError("لا يمكن إلغاء فاتورة مسوّاة — راجع المحاسبة.")
    booking_id = int(rc.booking_id or 0)
    if booking_id:
        return admin_void_room_charge_sale(
            db,
            charge_id=int(charge_id),
            booking_id=booking_id,
            user_id=user_id,
            reason=reason,
            restore_inventory=restore_inventory,
        )
    return _void_room_charge_sale_core(
        db,
        rc=rc,
        user_id=user_id,
        reason=reason,
        restore_inventory=restore_inventory,
    )


def admin_void_room_charge_sale(
    db: Session,
    *,
    charge_id: int,
    booking_id: int,
    user_id: int | None,
    reason: str,
    restore_inventory: bool = True,
) -> RoomCharge:
    """إلغاء فاتورة مطعم على الشقة — كأنها لم تكن (مخزون اختياري + folio)."""
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise RoomChargeAdminError("اذكر سبب الإلغاء (3 أحرف على الأقل).")

    rc = db.get(RoomCharge, int(charge_id), options=(selectinload(RoomCharge.sale),))
    if rc is None:
        raise RoomChargeAdminError("قيد الشقة غير موجود.")
    if int(rc.booking_id or 0) != int(booking_id):
        raise RoomChargeAdminError("هذه الفاتورة غير مربوطة بهذا الحجز.")
    if rc.is_settled:
        raise RoomChargeAdminError("لا يمكن إلغاء فاتورة مسوّاة — استخدم فصل أو استرداد.")

    sale = load_sale_with_lines(db, int(rc.sale_id))
    if sale is None:
        raise RoomChargeAdminError("فاتورة البيع غير موجودة.")
    if sale.status == SaleStatus.CANCELLED:
        raise RoomChargeAdminError("الفاتورة ملغاة مسبقاً.")
    if sale.context_type != SaleContext.ROOM:
        raise RoomChargeAdminError("هذا الإجراء لفواتير الشقة/المطعم على الحجز فقط.")

    paid = sum_sale_payments(db, int(sale.id))
    if paid > Decimal("0.001"):
        raise RoomChargeAdminError(
            "لا يمكن الإلغاء — توجد دفعات على الفاتورة. استخدم الاسترداد أولاً."
        )

    return _void_room_charge_sale_core(
        db,
        rc=rc,
        user_id=user_id,
        reason=reason,
        booking_id=int(booking_id),
        restore_inventory=restore_inventory,
    )


def _void_room_charge_sale_core(
    db: Session,
    *,
    rc: RoomCharge,
    user_id: int | None,
    reason: str,
    booking_id: int | None = None,
    restore_inventory: bool = True,
) -> RoomCharge:
    sale = load_sale_with_lines(db, int(rc.sale_id))
    if sale is None:
        raise RoomChargeAdminError("فاتورة البيع غير موجودة.")
    if sale.status == SaleStatus.CANCELLED:
        raise RoomChargeAdminError("الفاتورة ملغاة مسبقاً.")
    if sale.context_type != SaleContext.ROOM:
        raise RoomChargeAdminError("هذا الإجراء لفواتير الشقة/المطعم على الحجز فقط.")

    if restore_inventory:
        void_items: list[tuple] = []
        for ln in list(sale.lines or []):
            qty = Decimal(str(ln.quantity or 0))
            if qty > 0:
                void_items.append((ln, qty))

        if void_items:
            from modules.sales.void_service import _restore_inventory_for_void

            _restore_inventory_for_void(
                db,
                sale_id=int(sale.id),
                items=void_items,
                user_id=user_id,
                note=f"إلغاء إداري فاتورة شقة #{sale.id}: {reason}"[:500],
            )

    sale.status = SaleStatus.CANCELLED
    sale.booking_id = None
    rc.booking_id = None
    rc.is_settled = True
    inv_note = "" if restore_inventory else " | بدون إرجاع مخزون"
    note_body = f"إلغاء إداري: {reason}{inv_note}"
    if DETACH_NOTE_MARKER not in note_body:
        note_body = f"{note_body} | {DETACH_NOTE_MARKER}"
    rc.note = ((rc.note or "").strip() + f" | {note_body}").strip(" |")

    db.flush()
    if booking_id:
        _recalc_booking_payments(db, int(booking_id))
        _audit(
            db,
            booking_id=int(booking_id),
            user_id=user_id,
            action="void_room_charge",
            detail=f"إلغاء فاتورة #{sale.id} — {reason}{inv_note}",
        )
    try:
        from modules.notifications.marketing_hooks import emit_order_cancelled

        emit_order_cancelled(db, sale, reason=reason)
    except Exception:  # noqa: BLE001
        pass
    return rc


def _unlink_booking_services_for_sale(
    db: Session, *, booking_id: int, sale_id: int
) -> int:
    """يحذف بنود خدمات الحجز المرتبطة بنفس فاتورة المطعم حتى لا تبقى في الفوليو."""
    try:
        from modules.hotel.booking_models import HotelBookingService

        rows = list(
            db.scalars(
                select(HotelBookingService).where(
                    HotelBookingService.booking_id == int(booking_id),
                    HotelBookingService.sale_id == int(sale_id),
                )
            ).all()
        )
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0
    for svc in rows:
        db.delete(svc)
    if rows:
        db.flush()
    return len(rows)


def _recalc_booking_payments(db: Session, booking_id: int) -> None:
    try:
        from modules.hotel.booking_service import get_booking, _recalc_payment_status

        b = get_booking(db, int(booking_id))
        if b is not None:
            _recalc_payment_status(db, b)
    except Exception:  # noqa: BLE001
        pass


def _audit(
    db: Session,
    *,
    booking_id: int,
    user_id: int | None,
    action: str,
    detail: str,
) -> None:
    try:
        from modules.hotel.booking_models import HotelAuditLog

        db.add(
            HotelAuditLog(
                entity_type="booking",
                entity_id=int(booking_id),
                action=action,
                reason=detail[:500],
                user_id=user_id,
            )
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass


def admin_void_selected_pos_sales_for_booking(
    db: Session,
    booking_id: int,
    sale_ids: list[int],
    *,
    user_id: int | None = None,
    reason: str = "إلغاء جماعي لفواتير مطعم من الحجز",
) -> int:
    """يلغي (يحذف محاسبياً) فواتير مطعم محددة على الحجز — غير المدفوعة فقط."""
    reason = (reason or "").strip() or "إلغاء جماعي لفواتير مطعم من الحجز"
    n = 0
    last_err: Exception | None = None
    for sid in sale_ids:
        rc = db.scalar(
            select(RoomCharge)
            .where(
                RoomCharge.sale_id == int(sid),
                RoomCharge.booking_id == int(booking_id),
            )
            .options(selectinload(RoomCharge.sale))
        )
        if rc is None:
            # قيد بلا booking_id لكن البيع مربوط — حاول عبر الشقة
            rc = db.scalar(
                select(RoomCharge)
                .where(RoomCharge.sale_id == int(sid), RoomCharge.is_settled.is_(False))
                .options(selectinload(RoomCharge.sale))
            )
            if rc is None:
                continue
        try:
            if int(rc.booking_id or 0) == int(booking_id):
                admin_void_room_charge_sale(
                    db,
                    charge_id=int(rc.id),
                    booking_id=int(booking_id),
                    user_id=user_id,
                    reason=reason,
                )
            else:
                admin_void_open_room_charge(
                    db,
                    charge_id=int(rc.id),
                    room_id=int(rc.room_id),
                    user_id=user_id,
                    reason=reason,
                )
            n += 1
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    if n <= 0 and last_err is not None:
        raise last_err
    if n > 0:
        try:
            from modules.hotel.folio import clear_folio_cache

            clear_folio_cache(db)
        except Exception:  # noqa: BLE001
            pass
        _recalc_booking_payments(db, int(booking_id))
        _audit(
            db,
            booking_id=int(booking_id),
            user_id=user_id,
            action="void_selected_pos",
            detail=f"إلغاء جماعي لـ {n} فاتورة مطعم — {reason}",
        )
    return n


def admin_settle_selected_room_charges_for_booking(
    db: Session,
    booking_id: int,
    sale_ids: list[int],
    *,
    user_id: int | None = None,
    from_payment_method_id: int | None = None,
    bank_ref: str = "",
) -> int:
    """تسوية فندق→مطعم جماعية للفواتير المحددة على الحجز (تبقى مستحقة على النزيل)."""
    from modules.hotel.service import (
        HotelError,
        TreasuryTransferSplit,
        settle_charges_to_room_account,
    )
    from modules.hotel.restaurant_settle import (
        pick_hotel_treasury_with_balance,
        restaurant_settle_target_pm,
    )

    charge_ids: list[int] = []
    for sid in sale_ids:
        rc = db.scalar(
            select(RoomCharge).where(
                RoomCharge.sale_id == int(sid),
                RoomCharge.is_settled.is_(False),
            )
        )
        if rc is None:
            continue
        # اسمح إن كانت مربوطة بهذا الحجز أو على نفس شقة الحجز بلا ربط بعد الفصل الجزئي
        booking = db.get(HotelBooking, int(booking_id))
        if booking is None:
            raise RoomChargeAdminError("الحجز غير موجود.")
        if int(rc.booking_id or 0) not in (0, int(booking_id)):
            continue
        if int(rc.room_id or 0) != int(booking.room_id or 0):
            continue
        if int(rc.booking_id or 0) == 0:
            rc.booking_id = int(booking_id)
            sale = db.get(Sale, int(sid))
            if sale is not None and getattr(sale, "booking_id", None) is None:
                if sale_in_stay_window(sale, booking):
                    sale.booking_id = int(booking_id)
                else:
                    continue
        charge_ids.append(int(rc.id))

    if not charge_ids:
        raise RoomChargeAdminError("لا توجد فواتير مفتوحة صالحة للتسوية من المحدد.")

    bank_ref = (bank_ref or "").strip()
    if not bank_ref:
        raise RoomChargeAdminError(
            "أدخل رقم مرجع التحويل من توا بعد تنفيذ التحويل، ثم سجّل التسوية."
        )

    from modules.refunds.service import sale_outstanding_total

    total = Decimal("0")
    for cid in charge_ids:
        rc = db.get(RoomCharge, cid)
        if rc is None:
            continue
        total += sale_outstanding_total(db, int(rc.sale_id))
    total = total.quantize(Decimal("0.001"))
    if total <= Decimal("0.0005"):
        raise RoomChargeAdminError("لا يوجد مبلغ متبقٍ للتسوية.")

    from_pm = from_payment_method_id
    if from_pm is None:
        try:
            picked = pick_hotel_treasury_with_balance(db, total)
            from_pm = int(picked.id)
        except Exception as exc:  # noqa: BLE001
            raise RoomChargeAdminError(str(exc)) from exc
    to_pm = restaurant_settle_target_pm(db)

    try:
        settled = settle_charges_to_room_account(
            db,
            charge_ids=charge_ids,
            user_id=user_id,
            from_payment_method_id=None,
            transfers=[
                TreasuryTransferSplit(
                    from_payment_method_id=int(from_pm),
                    to_payment_method_id=int(to_pm.id),
                    amount=total,
                    bank_ref=bank_ref,
                )
            ],
        )
    except HotelError as exc:
        raise RoomChargeAdminError(str(exc)) from exc

    n = len(settled)
    _audit(
        db,
        booking_id=int(booking_id),
        user_id=user_id,
        action="settle_selected_pos",
        detail=f"تسوية جماعية لـ {n} فاتورة مطعم — مرجع {bank_ref}",
    )
    try:
        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    _recalc_booking_payments(db, int(booking_id))
    return n


def _release_company_usage_for_room_charge(
    db: Session, *, booking_id: int, company_amount, service_code: str | None
) -> None:
    company_amt = Decimal(str(company_amount or 0))
    if company_amt <= Decimal("0.0005"):
        return
    try:
        from modules.hotel.company_agreement_service import get_booking_rule

        code = (service_code or "POS_RESTAURANT").strip().upper() or "POS_RESTAURANT"
        rule = get_booking_rule(db, int(booking_id), code)
        if rule is None:
            return
        used = Decimal(str(getattr(rule, "company_used_amount", None) or 0))
        rule.company_used_amount = max(Decimal("0"), used - company_amt).quantize(
            Decimal("0.001")
        )
        used_qty = Decimal(str(getattr(rule, "company_used_qty", None) or 0))
        rule.company_used_qty = max(Decimal("0"), used_qty - Decimal("1")).quantize(
            Decimal("0.0001")
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass


def _recalc_booking_after_restaurant_change(
    db: Session, booking_id: int, *, user_id: int | None = None
) -> None:
    from modules.hotel.booking_service import (
        _recalc_payment_status,
        auto_cover_booking_wallets,
        get_booking,
    )

    booking = get_booking(db, int(booking_id))
    if booking is None:
        return
    try:
        _recalc_payment_status(db, booking)
    except Exception:  # noqa: BLE001
        pass
    try:
        auto_cover_booking_wallets(db, booking, user_id=user_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.hotel.booking_debts import sync_open_debts_with_folio

        sync_open_debts_with_folio(db, int(booking_id), user_id=user_id)
    except Exception:  # noqa: BLE001
        pass


def transfer_restaurant_room_charge(
    db: Session,
    *,
    charge_id: int,
    target_room_id: int,
    user_id: int | None = None,
    reason: str | None = None,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
) -> RoomCharge:
    """نقل فاتورة مطعم مفتوحة من شقة إلى شقة أخرى (مسكّنة)."""
    from modules.hotel.booking_models import BookingStatus, HotelBooking, HotelBookingService
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast
    from modules.hotel.company_agreement_service import allocate_charge
    from modules.hotel.laundry_service import sale_is_hotel_laundry
    from modules.hotel.models import HotelRoom
    from sqlalchemy import update

    rc = db.get(RoomCharge, int(charge_id), options=(selectinload(RoomCharge.sale),))
    if rc is None:
        raise RoomChargeAdminError("قيد الشقة غير موجود.")
    if rc.is_settled:
        raise RoomChargeAdminError(
            "لا يمكن نقل فاتورة مسوّاة — راجع الاستقبال أو المحاسبة."
        )

    sale = load_sale_with_lines(db, int(rc.sale_id))
    if sale is None:
        raise RoomChargeAdminError("فاتورة البيع غير موجودة.")
    if sale.status != SaleStatus.COMPLETED:
        raise RoomChargeAdminError("لا يمكن نقل فاتورة غير مكتملة.")
    if sale.context_type != SaleContext.ROOM:
        raise RoomChargeAdminError("هذا الإجراء لفواتير الشقة/المطعم فقط.")
    if sale_is_hotel_laundry(db, sale):
        raise RoomChargeAdminError("فاتورة مغسلة — انقلها من شاشة المغسلة.")
    if sale_is_hotel_breakfast(db, sale):
        raise RoomChargeAdminError("فاتورة إفطار مشمول — راجع الاستقبال.")

    paid = sum_sale_payments(db, int(sale.id))
    if paid > Decimal("0.001"):
        raise RoomChargeAdminError(
            "لا يمكن النقل — توجد دفعات على الفاتورة. استخدم الاسترداد أولاً."
        )

    source_booking_id = int(rc.booking_id or sale.booking_id or 0)
    if not source_booking_id:
        raise RoomChargeAdminError("الفاتورة غير مربوطة بحجز — اربطها أولاً ثم انقلها.")

    target_room = db.get(HotelRoom, int(target_room_id))
    if target_room is None or not target_room.is_active:
        raise RoomChargeAdminError("الشقة الهدف غير موجودة أو غير نشطة.")

    target_booking = db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == int(target_room_id),
            HotelBooking.booking_status == BookingStatus.CHECKED_IN,
        )
        .order_by(HotelBooking.id.desc())
        .limit(1)
    )
    if target_booking is None:
        raise RoomChargeAdminError("لا يوجد نزيل مسكّن في الشقة الهدف.")
    if int(target_booking.id) == source_booking_id:
        raise RoomChargeAdminError("الشقة الهدف هي نفسها الشقة الحالية.")

    source_booking = db.get(HotelBooking, source_booking_id)
    source_room_no = "—"
    if source_booking and source_booking.room_id:
        src_room = db.get(HotelRoom, int(source_booking.room_id))
        if src_room is not None:
            source_room_no = str(src_room.number or "—")
    elif rc.room_id:
        src_room = db.get(HotelRoom, int(rc.room_id))
        if src_room is not None:
            source_room_no = str(src_room.number or "—")
    target_room_no = str(target_room.number or "—")

    amount = Decimal(str(sale.total or 0)).quantize(Decimal("0.001"))
    reason_s = (reason or "").strip()
    move_note = f"نُقل من شقة {source_room_no} إلى {target_room_no}"
    if reason_s:
        move_note = f"{move_note} — {reason_s}"

    old_company = Decimal(str(rc.company_amount or 0))
    old_code = (rc.service_code or "POS_RESTAURANT").strip().upper() or "POS_RESTAURANT"
    _release_company_usage_for_room_charge(
        db,
        booking_id=source_booking_id,
        company_amount=old_company,
        service_code=old_code,
    )

    split = allocate_charge(
        db,
        int(target_booking.id),
        amount=amount,
        service_code="POS_RESTAURANT",
        quantity=Decimal("1"),
        name_ar=f"فاتورة مطعم #{sale.id}",
        consume_limit=True,
    )

    guest_name = (
        (target_booking.guest_name or "").strip()
        or (rc.guest_name_snapshot or "").strip()
        or None
    )
    rc.room_id = int(target_room_id)
    rc.booking_id = int(target_booking.id)
    rc.guest_name_snapshot = guest_name
    rc.service_code = "POS_RESTAURANT"
    rc.folio_side = split.folio_side
    rc.company_amount = split.company_amount
    rc.guest_amount = split.guest_amount
    rc.note = ((rc.note or "").strip() + f" | {move_note}").strip(" |")[:500]
    sale.booking_id = int(target_booking.id)
    db.flush()

    # إن وُجد بند خدمة مرتبط بالفاتورة (بعد تسوية سابقة أو مسار قديم): لا تغيّر booking_id عبر ORM
    svc_rows = list(
        db.scalars(
            select(HotelBookingService).where(
                HotelBookingService.sale_id == int(sale.id)
            )
        ).all()
    )
    for svc in svc_rows:
        svc_id = int(svc.id)
        old_notes = (svc.notes or "").strip()
        new_notes = f"{old_notes} · {move_note}".strip(" ·") if old_notes else move_note
        show_on_guest = bool(split.guest_amount > Decimal("0.0005"))
        db.execute(
            update(HotelBookingService)
            .where(HotelBookingService.id == svc_id)
            .values(
                booking_id=int(target_booking.id),
                company_amount=split.company_amount,
                guest_amount=split.guest_amount,
                folio_side=split.folio_side,
                charged_to_guest=show_on_guest,
                notes=new_notes,
                service_code="POS_RESTAURANT",
            )
        )
        db.expire(svc)
    if source_booking is not None:
        try:
            db.expire(source_booking, ["services"])
        except Exception:  # noqa: BLE001
            pass
    try:
        db.expire(target_booking, ["services"])
    except Exception:  # noqa: BLE001
        pass
    db.flush()

    _recalc_booking_after_restaurant_change(db, source_booking_id, user_id=user_id)
    _recalc_booking_after_restaurant_change(
        db, int(target_booking.id), user_id=user_id
    )

    _audit(
        db,
        booking_id=source_booking_id,
        user_id=user_id,
        action="transfer_restaurant_out",
        detail=f"{move_note} — فاتورة #{sale.id} ({amount} د.ل)",
    )
    _audit(
        db,
        booking_id=int(target_booking.id),
        user_id=user_id,
        action="transfer_restaurant_in",
        detail=f"{move_note} — فاتورة #{sale.id} ({amount} د.ل)",
    )

    try:
        from modules.session_activity.models import DOMAIN_RESTAURANT
        from modules.session_activity.service import log_session_event

        log_session_event(
            db,
            domain=DOMAIN_RESTAURANT,
            action="restaurant_transfer",
            summary_ar=f"{move_note} — فاتورة #{sale.id} — {amount} د.ل"[:400],
            actor_user_id=user_id,
            actor_employee_id=actor_employee_id,
            actor_name=actor_name,
            entity_type="sale",
            entity_id=int(sale.id),
            meta={
                "booking_id": int(target_booking.id),
                "sale_id": int(sale.id),
                "room_id": int(target_room_id),
                "charge_id": int(rc.id),
                "amount": str(amount),
            },
        )
    except Exception:  # noqa: BLE001
        pass

    return rc


def void_restaurant_room_charge(
    db: Session,
    *,
    charge_id: int,
    reason: str,
    user_id: int | None = None,
    room_id: int | None = None,
    booking_id: int | None = None,
    restore_inventory: bool = True,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
) -> RoomCharge:
    """إلغاء فاتورة مطعم على شقة (خطأ اختيار شقة أو طلب خاطئ)."""
    from modules.hotel.breakfast_settle import sale_is_hotel_breakfast
    from modules.hotel.laundry_service import sale_is_hotel_laundry

    reason_s = (reason or "").strip()
    if len(reason_s) < 3:
        raise RoomChargeAdminError("اذكر سبب الإلغاء (3 أحرف على الأقل).")

    rc = db.get(RoomCharge, int(charge_id), options=(selectinload(RoomCharge.sale),))
    if rc is None:
        raise RoomChargeAdminError("قيد الشقة غير موجود.")
    if room_id is not None and int(rc.room_id or 0) != int(room_id):
        raise RoomChargeAdminError("هذه الفاتورة لا تخص هذه الشقة.")
    if booking_id is not None and int(rc.booking_id or 0) != int(booking_id):
        raise RoomChargeAdminError("هذه الفاتورة غير مربوطة بهذا الحجز.")

    sale = load_sale_with_lines(db, int(rc.sale_id))
    if sale is not None and sale_is_hotel_laundry(db, sale):
        raise RoomChargeAdminError("فاتورة مغسلة — احذفها من شاشة المغسلة.")
    if sale is not None and sale_is_hotel_breakfast(db, sale):
        raise RoomChargeAdminError("فاتورة إفطار مشمول — راجع الاستقبال.")

    bid = int(booking_id or rc.booking_id or 0)
    if bid:
        result = admin_void_room_charge_sale(
            db,
            charge_id=int(charge_id),
            booking_id=bid,
            user_id=user_id,
            reason=reason_s,
            restore_inventory=restore_inventory,
        )
    else:
        result = admin_void_open_room_charge(
            db,
            charge_id=int(charge_id),
            room_id=int(room_id or rc.room_id),
            user_id=user_id,
            reason=reason_s,
            restore_inventory=restore_inventory,
        )

    try:
        from modules.session_activity.models import DOMAIN_RESTAURANT
        from modules.session_activity.service import log_session_event

        amount = Decimal(str(getattr(sale, "total", None) or 0)).quantize(
            Decimal("0.001")
        )
        log_session_event(
            db,
            domain=DOMAIN_RESTAURANT,
            action="restaurant_void",
            summary_ar=f"حذف فاتورة مطعم #{rc.sale_id} — {amount} د.ل — {reason_s}"[
                :400
            ],
            actor_user_id=user_id,
            actor_employee_id=actor_employee_id,
            actor_name=actor_name,
            entity_type="sale",
            entity_id=int(rc.sale_id),
            meta={
                "booking_id": bid or None,
                "sale_id": int(rc.sale_id),
                "charge_id": int(rc.id),
                "amount": str(amount),
            },
        )
    except Exception:  # noqa: BLE001
        pass

    return result

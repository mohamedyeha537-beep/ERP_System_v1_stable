"""تسكين تلقائي للحجوزات المؤكدة عند حلول موعد الوصول.

إن نسي الموظف زر «تسكين»، يُحوَّل الحجز من مؤكد → مسكّن بعد وقت الدخول الافتراضي
طالما الشقة جاهزة وغير مشغولة بحجز آخر.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind
from modules.settings.service import get_bool, get_setting, set_setting

log = logging.getLogger("hotel.auto_checkin")

SETTING_ENABLED = "hotel_auto_check_in_enabled"
SETTING_TICK_AT = "hotel_auto_check_in_last_tick_at"
TICK_INTERVAL_SECONDS = 300  # ~5 دقائق — مثل No Show / المغادرة المتأخرة


def _parse_hhmm(raw: str, default: str = "14:00") -> tuple[int, int]:
    text = (raw or default).strip() or default
    try:
        parts = text.split(":")
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        return max(0, min(23, h)), max(0, min(59, m))
    except (TypeError, ValueError):
        return 14, 0


def auto_check_in_enabled(db: Session) -> bool:
    return get_bool(db, SETTING_ENABLED, True)


def auto_check_in_due_at(db: Session, check_in_day: date) -> datetime:
    """لحظة بدء التسكين التلقائي ليوم الوصول (توقيت المحل)."""
    from app.datetime_local import now_local

    h, m = _parse_hhmm(get_setting(db, "hotel_default_check_in_time", "14:00") or "14:00")
    tz = now_local().tzinfo or timezone.utc
    return datetime(check_in_day.year, check_in_day.month, check_in_day.day, h, m, tzinfo=tz)


def list_due_auto_check_in(
    db: Session, *, now: datetime | None = None
) -> list[HotelBooking]:
    """حجوزات مؤكدة حان موعد تسكينها ولم تُسكَّن بعد."""
    if not auto_check_in_enabled(db):
        return []
    from app.datetime_local import now_local

    local_now = now_local() if now is None else now
    if local_now.tzinfo is None:
        local_now = local_now.replace(tzinfo=timezone.utc)
    today = local_now.date()

    rows = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.booking_status == BookingStatus.CONFIRMED,
                HotelBooking.record_kind != RecordKind.QUOTATION,
                HotelBooking.check_in <= today,
                HotelBooking.room_id.is_not(None),
            )
        ).all()
    )
    due: list[HotelBooking] = []
    for b in rows:
        # لا تُسكَّن بعد يوم المغادرة المجدول — تلك حالة No Show / إلغاء
        if b.check_out and b.check_out < today:
            continue
        due_at = auto_check_in_due_at(db, b.check_in)
        if local_now >= due_at:
            due.append(b)
    return due


def process_auto_check_in_tick(db: Session, *, now: datetime | None = None) -> int:
    """يُسكّن الحجوزات المستحقة. يتخطى الشقة غير الجاهزة أو المتعارضة."""
    from modules.hotel.audit import log_audit
    from modules.hotel.availability import NOT_RENTABLE_STATUSES
    from modules.hotel.booking_service import BookingError, check_in_booking
    from modules.hotel.models import HotelRoom

    if not auto_check_in_enabled(db):
        return 0

    count = 0
    for booking in list_due_auto_check_in(db, now=now):
        room_id = int(booking.room_id or 0)
        if room_id <= 0:
            continue
        room = db.get(HotelRoom, room_id)
        if room is None or not room.is_active:
            continue
        if room.physical_status in NOT_RENTABLE_STATUSES:
            log.info(
                "auto_checkin skip booking=%s room=%s status=%s",
                booking.id,
                room_id,
                getattr(room.physical_status, "value", room.physical_status),
            )
            continue
        try:
            check_in_booking(
                db,
                int(booking.id),
                room_id=room_id,
                user_id=None,
                override_early_block=True,
            )
            log_audit(
                db,
                entity_type="booking",
                entity_id=int(booking.id),
                action="auto_check_in",
                reason="تسكين تلقائي — حلول موعد الوصول دون ضغط زر التسكين",
                user_id=None,
            )
            count += 1
            log.info("auto_checkin ok booking=%s room=%s", booking.id, room_id)
        except BookingError as exc:
            log.info("auto_checkin skip booking=%s: %s", booking.id, exc)
            continue
        except Exception as exc:  # noqa: BLE001
            log.warning("auto_checkin error booking=%s: %s", booking.id, exc)
            continue
    return count


def ensure_auto_check_in_defaults(db: Session) -> None:
    if not (get_setting(db, SETTING_ENABLED) or "").strip():
        set_setting(db, SETTING_ENABLED, "1")

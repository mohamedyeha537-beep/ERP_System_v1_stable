"""فترة محاسبة المطعم بعد التصفير — للإدارة الجديدة."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from modules.settings.service import get_setting, set_setting

RESTAURANT_ACCOUNTING_START_SETTING = "restaurant_accounting_start_date"


def _store_tz(db: Session) -> ZoneInfo:
    raw = (get_setting(db, "store_timezone", "Africa/Tripoli") or "Africa/Tripoli").strip()
    try:
        return ZoneInfo(raw)
    except Exception:  # noqa: BLE001
        return ZoneInfo("Africa/Tripoli")


def get_restaurant_accounting_start(db: Session) -> date | None:
    raw = (get_setting(db, RESTAURANT_ACCOUNTING_START_SETTING, "") or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def infer_restaurant_accounting_start(db: Session) -> date | None:
    """إن لم يُسجَّل التصفير: استنتج من أقدم مبيعة/جلسة مطعم متبقية."""
    from sqlalchemy import func, select, text

    candidates: list[date] = []
    try:
        from modules.sales.models import Sale

        raw = db.scalar(select(func.min(Sale.created_at)))
        if raw is not None:
            candidates.append(raw.date() if hasattr(raw, "date") else raw)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.pos_shifts.models import PosShift

        raw = db.scalar(select(func.min(PosShift.opened_at)))
        if raw is not None:
            candidates.append(raw.date() if hasattr(raw, "date") else raw)
    except Exception:  # noqa: BLE001
        try:
            raw = db.execute(text("SELECT MIN(opened_at) FROM pos_shifts")).scalar()
            if raw is not None:
                candidates.append(raw.date() if hasattr(raw, "date") else raw)
        except Exception:  # noqa: BLE001
            pass
    return min(candidates) if candidates else None


def ensure_restaurant_accounting_start(db: Session) -> date | None:
    """يعيد التاريخ المحفوظ، أو يستنتجه ويحفظه إن وُجدت حركات مطعم."""
    existing = get_restaurant_accounting_start(db)
    if existing is not None:
        return existing
    inferred = infer_restaurant_accounting_start(db)
    if inferred is None:
        return None
    set_setting(db, RESTAURANT_ACCOUNTING_START_SETTING, inferred.isoformat())
    return inferred


def mark_restaurant_accounting_reset(
    db: Session, *, on: date | None = None
) -> date:
    """يثبّت يوم التصفير كتاريخ بداية تقارير المطعم."""
    day = on or datetime.now(_store_tz(db)).date()
    set_setting(db, RESTAURANT_ACCOUNTING_START_SETTING, day.isoformat())
    return day


def restaurant_accounting_start_datetime(db: Session) -> datetime | None:
    day = ensure_restaurant_accounting_start(db) or get_restaurant_accounting_start(db)
    if day is None:
        return None
    return datetime.combine(day, time.min, tzinfo=_store_tz(db))


def clamp_period_to_restaurant_accounting(
    db: Session,
    start: datetime,
    end: datetime,
) -> tuple[datetime, datetime, bool]:
    """يرفع بداية الفترة إلى يوم التصفير إن وُجد. يعيد (start, end, clamped?)."""
    floor = restaurant_accounting_start_datetime(db)
    if floor is None:
        return start, end, False
    # وحّد timezone للمقارنة
    if start.tzinfo is None and floor.tzinfo is not None:
        start = start.replace(tzinfo=floor.tzinfo)
    if end.tzinfo is None and floor.tzinfo is not None:
        end = end.replace(tzinfo=floor.tzinfo)
    if start >= floor:
        return start, end, False
    clamped_start = floor
    if end < clamped_start:
        # فترة قبل التصفير بالكامل → نافذة يوم التصفير فارغة تقريباً
        end = clamped_start + timedelta(seconds=1)
    return clamped_start, end, True

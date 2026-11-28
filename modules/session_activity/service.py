"""تسجيل واستعلام أحداث نشاط الجلسات."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.session_activity.models import (
    DOMAIN_HOTEL,
    DOMAIN_LAUNDRY,
    DOMAIN_RESTAURANT,
    SessionActivityEvent,
)

log = logging.getLogger(__name__)

ACTION_LABELS_AR: dict[str, str] = {
    "line_add": "إضافة بند",
    "line_remove": "حذف بند",
    "qty_change": "تعديل كمية",
    "price_change": "تعديل سعر",
    "charge": "شحن / حفظ",
    "void": "إلغاء",
    "payment": "دفعة",
    "service_add": "إضافة خدمة",
    "audit": "تدقيق",
    "shift_close": "إقفال جلسة",
    "shift_close_refused": "رفض إقفال",
    "shift_handoff": "اعتماد خزينة",
    "shift_handoff_refused": "رفض اعتماد",
    "shift_handoff_revoke_refused": "رفض إلغاء اعتماد",
    "shortage_forgive": "عفو عجز",
    "shortage_forgive_refused": "رفض عفو",
}

DOMAIN_LABELS_AR: dict[str, str] = {
    DOMAIN_RESTAURANT: "المطعم",
    DOMAIN_HOTEL: "الفندق",
    DOMAIN_LAUNDRY: "المغسلة",
}


def _json_dump(data: Any | None) -> str | None:
    if data is None:
        return None
    try:
        return json.dumps(data, ensure_ascii=False, default=_json_default)
    except (TypeError, ValueError):
        return None


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return str(obj)


def log_session_event(
    db: Session,
    *,
    domain: str,
    action: str,
    summary_ar: str,
    shift_id: int | None = None,
    actor_user_id: int | None = None,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    before: Any | None = None,
    after: Any | None = None,
    meta: Any | None = None,
) -> SessionActivityEvent | None:
    """يكتب حدث نشاط جلسة. لا يرفع استثناءً حتى لا يكسر التدفق الأساسي."""
    try:
        domain_s = (domain or "").strip().lower()[:24]
        action_s = (action or "").strip()[:40]
        if not domain_s or not action_s:
            return None
        summary = (summary_ar or "").strip()[:400] or action_s
        name = (actor_name or "").strip()[:160] or None
        row = SessionActivityEvent(
            domain=domain_s,
            shift_id=int(shift_id) if shift_id is not None else None,
            actor_user_id=int(actor_user_id) if actor_user_id is not None else None,
            actor_employee_id=int(actor_employee_id) if actor_employee_id is not None else None,
            actor_name=name,
            action=action_s,
            entity_type=(entity_type or "").strip()[:40] or None,
            entity_id=int(entity_id) if entity_id is not None else None,
            summary_ar=summary,
            before_json=_json_dump(before),
            after_json=_json_dump(after),
            meta_json=_json_dump(meta),
        )
        db.add(row)
        db.flush()
        return row
    except Exception:  # noqa: BLE001
        log.exception("session_activity log failed domain=%s action=%s", domain, action)
        return None


def actor_from_pos_shift(
    db: Session, *, pos_shift_id: int | None, user_id: int | None = None
) -> tuple[int | None, int | None, str | None]:
    """(shift_id, employee_id, actor_name) من وردية الكاشير."""
    if pos_shift_id is None:
        return None, None, None
    try:
        from modules.pos_shifts.models import PosShift

        shift = db.get(PosShift, int(pos_shift_id))
        if shift is None:
            return None, None, None
        name = None
        emp = getattr(shift, "employee", None)
        if emp is not None:
            name = (getattr(emp, "full_name_ar", None) or "").strip() or None
        if not name and shift.employee_id:
            from modules.hr.models import Employee

            e = db.get(Employee, int(shift.employee_id))
            if e is not None:
                name = (e.full_name_ar or "").strip() or None
        if not name and (user_id or shift.user_id):
            from modules.authz.models import User

            u = db.get(User, int(user_id or shift.user_id))
            if u is not None:
                name = (getattr(u, "display_name", None) or getattr(u, "username", None) or "").strip() or None
        return int(shift.id), shift.employee_id, name
    except Exception:  # noqa: BLE001
        return int(pos_shift_id) if pos_shift_id else None, None, None


def open_hotel_shift_id(db: Session, user_id: int | None = None) -> int | None:
    try:
        from modules.hotel.shift_models import HotelShift, HotelShiftStatus

        q = select(HotelShift).where(HotelShift.status == HotelShiftStatus.OPEN)
        if user_id is not None:
            row = db.scalar(
                q.where(HotelShift.user_id == int(user_id))
                .order_by(HotelShift.id.desc())
                .limit(1)
            )
            if row is not None:
                return int(row.id)
        row = db.scalar(q.order_by(HotelShift.id.desc()).limit(1))
        return int(row.id) if row is not None else None
    except Exception:  # noqa: BLE001
        return None


def list_events(
    db: Session,
    *,
    domain: str,
    shift_id: int | None = None,
    actor_employee_id: int | None = None,
    day_from: datetime | None = None,
    day_to: datetime | None = None,
    action: str | None = None,
    q: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[SessionActivityEvent], int]:
    domain_s = (domain or "").strip().lower()
    base = select(SessionActivityEvent).where(SessionActivityEvent.domain == domain_s)
    count_q = (
        select(func.count())
        .select_from(SessionActivityEvent)
        .where(SessionActivityEvent.domain == domain_s)
    )
    if shift_id is not None:
        base = base.where(SessionActivityEvent.shift_id == int(shift_id))
        count_q = count_q.where(SessionActivityEvent.shift_id == int(shift_id))
    if actor_employee_id is not None:
        base = base.where(SessionActivityEvent.actor_employee_id == int(actor_employee_id))
        count_q = count_q.where(SessionActivityEvent.actor_employee_id == int(actor_employee_id))
    if day_from is not None:
        base = base.where(SessionActivityEvent.created_at >= day_from)
        count_q = count_q.where(SessionActivityEvent.created_at >= day_from)
    if day_to is not None:
        base = base.where(SessionActivityEvent.created_at < day_to)
        count_q = count_q.where(SessionActivityEvent.created_at < day_to)
    if action:
        base = base.where(SessionActivityEvent.action == action.strip())
        count_q = count_q.where(SessionActivityEvent.action == action.strip())
    needle = (q or "").strip()
    if needle:
        like = f"%{needle}%"
        base = base.where(SessionActivityEvent.summary_ar.ilike(like))
        count_q = count_q.where(SessionActivityEvent.summary_ar.ilike(like))

    total = int(db.execute(count_q).scalar_one() or 0)
    rows = list(
        db.scalars(
            base.order_by(SessionActivityEvent.id.desc()).offset(offset).limit(limit)
        ).all()
    )
    return rows, total


def list_laundry_session_keys(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    employee_id: int | None = None,
    limit: int = 40,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """جلسات مغسلة مجمّعة: موظف + يوم محلي تقريبي (UTC day bucket)."""
    day_expr = func.date(SessionActivityEvent.created_at)
    base = (
        select(
            SessionActivityEvent.actor_employee_id.label("emp_id"),
            SessionActivityEvent.actor_name.label("actor_name"),
            day_expr.label("day"),
            func.count().label("cnt"),
            func.min(SessionActivityEvent.created_at).label("first_at"),
            func.max(SessionActivityEvent.created_at).label("last_at"),
        )
        .where(SessionActivityEvent.domain == DOMAIN_LAUNDRY)
        .group_by(SessionActivityEvent.actor_employee_id, SessionActivityEvent.actor_name, day_expr)
    )
    if date_from is not None:
        base = base.where(SessionActivityEvent.created_at >= date_from)
    if date_to is not None:
        base = base.where(SessionActivityEvent.created_at < date_to)
    if employee_id is not None:
        base = base.where(SessionActivityEvent.actor_employee_id == int(employee_id))

    sub = base.subquery()
    total = int(db.execute(select(func.count()).select_from(sub)).scalar_one() or 0)
    rows = db.execute(
        select(sub)
        .order_by(sub.c.last_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    out: list[dict] = []
    for r in rows:
        emp_id = int(r.emp_id) if r.emp_id is not None else 0
        day_s = str(r.day)[:10] if r.day is not None else ""
        out.append(
            {
                "key": f"e{emp_id}-d{day_s}",
                "employee_id": emp_id or None,
                "actor_name": (r.actor_name or "").strip() or (f"#{emp_id}" if emp_id else "—"),
                "day": day_s,
                "event_count": int(r.cnt or 0),
                "first_at": r.first_at,
                "last_at": r.last_at,
            }
        )
    return out, total


def parse_laundry_session_key(key: str) -> tuple[int | None, date | None]:
    """يفكّ e{emp}-d{YYYY-MM-DD}."""
    raw = (key or "").strip()
    emp_id: int | None = None
    day: date | None = None
    if raw.startswith("e") and "-d" in raw:
        left, right = raw.split("-d", 1)
        try:
            emp_id = int(left[1:])
        except ValueError:
            emp_id = None
        try:
            day = date.fromisoformat(right[:10])
        except ValueError:
            day = None
    return emp_id, day


def day_bounds_utc(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)

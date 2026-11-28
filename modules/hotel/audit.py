"""سجل تدقيق الفندق."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy.orm import Session

from modules.hotel.booking_models import HotelAuditLog


def format_audit_value_display(action: str | None, value: str | None) -> str:
    """عرض مقروء لحقول التدقيق — يحوّل JSON تسوية المغادرة إلى ملخص عربي."""
    raw = (value or "").strip()
    if not raw:
        return "—"
    if not raw.startswith("{"):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return "تفاصيل تقنية (JSON)"
    if not isinstance(data, dict):
        return "تفاصيل تقنية (JSON)"
    if (action or "") == "check_out" or "actual_departure" in data:
        def _d(key: str, default: str = "0") -> str:
            v = data.get(key, default)
            return "0" if v is None else str(v)

        parts = [
            f"مغادرة {_d('actual_departure', '—')}",
            f"{_d('stayed_nights', '—')} ليلة",
        ]
        if data.get("is_early_departure"):
            parts.append(f"مبكرة (−{_d('cancelled_nights')} ليلة)")
        parts.append(f"إقامة {_d('accommodation_actual')} د.ل")
        proj = Decimal(str(data.get("projected_refund_due") or 0))
        refund = Decimal(str(data.get("refund_due") or 0))
        due = Decimal(str(data.get("balance_due") or 0))
        if proj > Decimal("0.0005"):
            parts.append(f"فائض متوقع {proj} د.ل")
        elif refund > Decimal("0.0005"):
            parts.append(f"رصيد {refund} د.ل")
        elif due > Decimal("0.0005"):
            parts.append(f"متبقٍ {due} د.ل")
        else:
            parts.append(f"مدفوع {_d('paid_amount')} د.ل · مسدّد")
        return " · ".join(parts)[:400]
    return "تفاصيل تقنية (JSON)"


def decorate_audit_rows(rows: list) -> list:
    """يضيف new_display / old_display للعرض في القالب."""
    out = []
    for row in rows:
        try:
            row.new_display = format_audit_value_display(
                getattr(row, "action", None), getattr(row, "new_value", None)
            )
            row.old_display = format_audit_value_display(
                getattr(row, "action", None), getattr(row, "old_value", None)
            )
        except Exception:  # noqa: BLE001
            row.new_display = getattr(row, "new_value", None) or "—"
            row.old_display = getattr(row, "old_value", None) or "—"
        out.append(row)
    return out


def log_audit(
    db: Session,
    *,
    entity_type: str,
    entity_id: int,
    action: str,
    field_name: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    reason: str | None = None,
    user_id: int | None = None,
    hotel_shift_id: int | None = None,
) -> HotelAuditLog:
    row = HotelAuditLog(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        field_name=field_name,
        old_value=old_value,
        new_value=new_value,
        reason=reason,
        user_id=user_id,
    )
    db.add(row)
    db.flush()
    try:
        from modules.session_activity.models import DOMAIN_HOTEL
        from modules.session_activity.service import log_session_event, open_hotel_shift_id

        shift_id = hotel_shift_id
        if shift_id is None:
            shift_id = open_hotel_shift_id(db, user_id=user_id)
        actor_name = None
        emp_id = None
        if user_id is not None:
            from modules.hr.service import get_employee_by_user_id

            emp = get_employee_by_user_id(db, int(user_id))
            if emp is not None:
                emp_id = int(emp.id)
                actor_name = (emp.full_name_ar or "").strip() or None
        parts = [action]
        if field_name:
            parts.append(field_name)
        if old_value or new_value:
            parts.append(f"{old_value or '—'} → {new_value or '—'}")
        if reason:
            parts.append(reason)
        summary = " · ".join(p for p in parts if p)[:400]
        log_session_event(
            db,
            domain=DOMAIN_HOTEL,
            action="audit",
            summary_ar=summary or f"{entity_type}#{entity_id}",
            shift_id=shift_id,
            actor_user_id=user_id,
            actor_employee_id=emp_id,
            actor_name=actor_name,
            entity_type=entity_type,
            entity_id=int(entity_id),
            before={"field": field_name, "value": old_value} if (field_name or old_value) else None,
            after={"field": field_name, "value": new_value} if (field_name or new_value) else None,
            meta={"reason": reason, "hotel_audit": True},
        )
    except Exception:  # noqa: BLE001
        pass
    return row

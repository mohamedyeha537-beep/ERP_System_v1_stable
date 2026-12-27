"""موافقة ساعات الإضافي عبر واتساب (مشرف الحضور / الأدمن)."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hr.models import AttendanceRecord, OvertimeApprovalStatus
from modules.notifications.action_handler import create_pending_action
from modules.notifications.models import NotificationAction, NotificationActionStatus
from modules.settings.service import get_setting, set_setting

OT_SUPERVISOR_PHONE_KEY = "attendance_ot_supervisor_phone"


def _normalize_phone(raw: str | None) -> str:
    from modules.messaging.phone_utils import normalize_whatsapp_phone

    return normalize_whatsapp_phone((raw or "").strip(), country_code="218")


def ot_supervisor_phone(db: Session) -> str:
    for key in (
        OT_SUPERVISOR_PHONE_KEY,
        "notification_hr_phones",
        "messaging_admin_phone",
    ):
        raw = (get_setting(db, key, "") or "").strip()
        # قد يكون أكثر من رقم مفصولاً بفاصلة
        first = raw.split(",")[0].strip() if raw else ""
        try:
            phone = _normalize_phone(first)
        except Exception:  # noqa: BLE001
            phone = ""
        if phone:
            return phone
    return ""


def save_ot_supervisor_phone(db: Session, raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        set_setting(db, OT_SUPERVISOR_PHONE_KEY, "")
        return ""
    phone = _normalize_phone(text)
    if not phone:
        raise ValueError("رقم واتساب مشرف الحضور غير صالح.")
    set_setting(db, OT_SUPERVISOR_PHONE_KEY, text.strip()[:40])
    return phone


def phones_match(a: str, b: str) -> bool:
    try:
        return _normalize_phone(a) == _normalize_phone(b) and bool(_normalize_phone(a))
    except Exception:  # noqa: BLE001
        return False


def pending_ot_action_for_attendance(
    db: Session, attendance_id: int
) -> NotificationAction | None:
    rows = list(
        db.scalars(
            select(NotificationAction)
            .where(
                NotificationAction.handled_status
                == NotificationActionStatus.PENDING.value,
                NotificationAction.action_key == "overtime_approval",
            )
            .order_by(NotificationAction.id.desc())
            .limit(40)
        ).all()
    )
    for row in rows:
        try:
            payload = json.loads(row.action_payload_json or "{}")
        except json.JSONDecodeError:
            continue
        if int(payload.get("attendance_id") or 0) == int(attendance_id):
            return row
    return None


def request_overtime_approval(db: Session, rec: AttendanceRecord) -> NotificationAction | None:
    """يرسل واتساب للمشرف بأزرار موافقة/رفض عند وجود إضافي معلّق."""
    if rec.overtime_approval_status != OvertimeApprovalStatus.PENDING:
        return None
    if int(rec.overtime_minutes or 0) <= 0:
        return None
    phone = ot_supervisor_phone(db)
    if not phone:
        return None

    from app.datetime_local import format_local_dt
    from modules.hr.models import Employee
    from modules.messaging.models import MessageChannel
    from modules.messaging.outbox import enqueue_message, send_outbox_item_now

    emp = db.get(Employee, rec.employee_id)
    name = emp.full_name_ar if emp else f"#{rec.employee_id}"
    ot_min = int(rec.overtime_minutes or 0)
    ot_h = round(ot_min / 60.0, 2)
    payload: dict[str, Any] = {
        "kind": "overtime_approval",
        "attendance_id": int(rec.id),
        "employee_id": int(rec.employee_id),
        "overtime_minutes": ot_min,
    }
    existing = pending_ot_action_for_attendance(db, int(rec.id))
    if existing is not None:
        existing.action_payload_json = json.dumps(payload, ensure_ascii=False)
        act = existing
    else:
        act = create_pending_action(db, action_key="overtime_approval", payload=payload)

    body = (
        f"⏱ طلب اعتماد ساعات إضافية\n"
        f"الموظف: {name}\n"
        f"سجل الحضور: #{rec.id}\n"
        f"دخول: {format_local_dt(rec.check_in, '%Y-%m-%d %H:%M')}\n"
        f"خروج: {format_local_dt(rec.check_out, '%Y-%m-%d %H:%M') if rec.check_out else '—'}\n"
        f"الإضافي المحسوب: {ot_h} ساعة ({ot_min} د)\n\n"
        f"لن تُحتسب مكافأة الإضافي إلا بعد الموافقة."
    )
    buttons = [
        {"text": "✓ موافقة إضافي", "id": f"ot_approve:{act.id}"},
        {"text": "✗ رفض إضافي", "id": f"ot_reject:{act.id}"},
    ]
    row = enqueue_message(
        db,
        body=body,
        channel=MessageChannel.WHATSAPP.value,
        phone=phone,
        event_type="hr.overtime_approval_requested",
        meta={
            "attendance_id": int(rec.id),
            "action_id": act.id,
            "buttons": buttons,
        },
    )
    db.flush()
    try:
        send_outbox_item_now(db, row)
    except Exception:  # noqa: BLE001
        pass
    return act


def execute_ot_decision(
    db: Session,
    act: NotificationAction,
    *,
    approved: bool,
    phone: str = "",
) -> str:
    try:
        payload = json.loads(act.action_payload_json or "{}")
    except json.JSONDecodeError:
        payload = {}
    att_id = int(payload.get("attendance_id") or 0)
    if att_id <= 0:
        raise ValueError("طلب إضافي غير صالح.")
    from modules.hr import service as hr

    if approved:
        mins = payload.get("overtime_minutes")
        try:
            mins_i = int(mins) if mins is not None else None
        except (TypeError, ValueError):
            mins_i = None
        hr.approve_overtime(db, att_id, approved_minutes=mins_i, approved_by_id=None)
        msg = f"تم اعتماد الإضافي لسجل الحضور #{att_id}."
    else:
        hr.reject_overtime(db, att_id, approved_by_id=None)
        msg = f"تم رفض الإضافي لسجل الحضور #{att_id}."
    act.handled_status = NotificationActionStatus.HANDLED.value
    from datetime import datetime, timezone

    act.handled_at = datetime.now(timezone.utc)
    act.received_from_phone = phone or act.received_from_phone
    act.result_message = msg
    db.flush()
    return msg

"""دفع جداول الحضور من POS إلى ZKBioTime (أفضل جهد حسب جداول الجهاز)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.hr.models import Employee, EmployeeStatus
from modules.hr.schedule import WEEKDAY_LABELS, list_employee_day_schedules, resolve_effective_schedule
from modules.hr.zkbio_config import get_zkbio_db_config

log = logging.getLogger("hr.zkbio_schedule_sync")


@dataclass
class SchedulePushResult:
    ok: bool
    message: str
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def _schedule_summary(db: Session, emp: Employee) -> str:
    from datetime import datetime, timezone

    parts: list[str] = []
    now = datetime.now(timezone.utc)
    # استخدم يوم الاثنين كمرجع ثم طبّق تخصيصات الأيام
    day_map = list_employee_day_schedules(db, emp.id)
    for dow, label in WEEKDAY_LABELS:
        # محاكاة يوم بهذا weekday
        # Monday=0 … نختار تاريخاً اصطناعياً
        base = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)  # Monday
        from datetime import timedelta

        probe = base + timedelta(days=dow)
        spec = resolve_effective_schedule(
            db,
            employee_id=emp.id,
            check_in=probe,
            work_shift=emp.work_shift,
        )
        if spec is None:
            continue
        if spec.is_rest_day or dow in day_map and day_map[dow].is_rest_day:
            parts.append(f"{label}: راحة")
        else:
            parts.append(f"{label}: {spec.start_time}-{spec.end_time}")
    return " | ".join(parts)[:480]


def push_schedules_to_zkbio(db: Session) -> SchedulePushResult:
    """يحدّث حقل ملاحظات/وصف الموظف في ZKBioTime بملخص الجدول إن وُجد العمود."""
    cfg = get_zkbio_db_config(db)
    if cfg is None or not (cfg.host or "").strip():
        return SchedulePushResult(ok=False, message="ZKBioTime غير مضبوط أو غير متصل.")

    employees = list(
        db.scalars(
            select(Employee).where(
                Employee.status == EmployeeStatus.ACTIVE,
                Employee.zk_emp_code.isnot(None),
            )
        ).all()
    )
    if not employees:
        return SchedulePushResult(ok=False, message="لا يوجد موظفون مربوطون بكود بصمة.")

    import psycopg2

    updated = 0
    skipped = 0
    errors: list[str] = []
    try:
        conn = psycopg2.connect(cfg.dsn())
    except Exception as exc:  # noqa: BLE001
        return SchedulePushResult(ok=False, message=f"تعذّر الاتصال بـ ZKBioTime: {exc}")

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_name = 'personnel_employee'
                """
            )
            cols = {r[0] for r in cur.fetchall()}
            # أعمدة شائعة للملاحظات في إصدارات ZKBioTime
            note_col = None
            for candidate in ("app_status", "city", "address", "office"):
                if candidate in cols:
                    note_col = candidate
                    break
            if note_col is None:
                return SchedulePushResult(
                    ok=False,
                    message=(
                        "قاعدة ZKBioTime لا تعرض عمود ملاحظات مناسب لكتابة الجدول. "
                        "الموظفون مربوطون — طبّق الجداول من واجهة ZKBioTime يدوياً أو حدّث الإصدار."
                    ),
                )
            for emp in employees:
                code = (emp.zk_emp_code or "").strip()
                if not code:
                    skipped += 1
                    continue
                summary = _schedule_summary(db, emp)
                if not summary:
                    skipped += 1
                    continue
                try:
                    cur.execute(
                        f"UPDATE personnel_employee SET {note_col} = %s WHERE emp_code = %s",
                        (f"POS-SCHED:{summary}", code),
                    )
                    if cur.rowcount:
                        updated += 1
                    else:
                        skipped += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{code}: {exc}")
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return SchedulePushResult(ok=False, message=str(exc)[:200], errors=errors)
    finally:
        conn.close()

    msg = f"تمت مزامنة جداول {updated} موظفاً إلى ZKBioTime ({note_col})."
    if skipped:
        msg += f" تخطّي {skipped}."
    if errors:
        msg += f" أخطاء: {len(errors)}."
    return SchedulePushResult(
        ok=True, message=msg, updated=updated, skipped=skipped, errors=errors[:5]
    )

"""جلسة موظف المغسلة — رقم سري لتمييز العامل وتتبع الطلبات على محطة مشتركة."""
from __future__ import annotations

from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.authz.kiosk import requires_laundry_pin
from modules.authz.models import User
from modules.hr.models import Employee, EmployeeStatus
from modules.hr.pos_pin import validate_pos_pin, verify_pos_pin
from modules.hr.service import get_employee_by_user_id


class LaundrySessionError(Exception):
    pass


def session_laundry_employee_id(request) -> int | None:
    raw = request.session.get("laundry_employee_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def clear_laundry_operator_session(request) -> None:
    request.session.pop("laundry_employee_id", None)
    request.session.pop("laundry_operator_name", None)


def set_laundry_operator_session(request, emp: Employee) -> None:
    request.session["laundry_employee_id"] = int(emp.id)
    request.session["laundry_operator_name"] = (emp.full_name_ar or "").strip() or f"#{emp.id}"


def session_laundry_operator_name(request) -> str | None:
    name = (request.session.get("laundry_operator_name") or "").strip()
    return name or None


def _employee_is_laundry(emp: Employee) -> bool:
    if getattr(emp, "is_laundry_staff", False):
        return True
    return False


def list_laundry_employees_with_pin(db: Session) -> list[Employee]:
    active = list(
        db.scalars(
            select(Employee).where(
                Employee.status == EmployeeStatus.ACTIVE,
                Employee.pos_pin_hash.isnot(None),
            )
        ).all()
    )
    return [e for e in active if _employee_is_laundry(e)]


def authenticate_laundry_employee_pin(db: Session, user: User, pin: str) -> Employee:
    """أي رقم سري لموظف مغسلة نشط — مع تفضيل الموظف المرتبط بحساب الدخول."""
    try:
        pin = validate_pos_pin(pin)
    except ValueError as e:
        raise LaundrySessionError(str(e)) from e

    employees = list_laundry_employees_with_pin(db)
    if not employees:
        raise LaundrySessionError(
            "لا يوجد موظف مغسلة برقم سري — عرّف موظفاً من الموارد البشرية وفعّل «موظف مغسلة»."
        )

    matches = [e for e in employees if verify_pos_pin(pin, e.pos_pin_hash)]
    if not matches:
        raise LaundrySessionError("الرقم السري غير صحيح.")

    linked = get_employee_by_user_id(db, user.id)
    if linked is not None and linked in matches:
        return linked
    if len(matches) > 1:
        raise LaundrySessionError(
            "الرقم السري مشترك بين أكثر من موظف — استخدم رقماً فريداً لكل عامل."
        )
    return matches[0]


def require_laundry_operator_session(
    request, db: Session, user: User
) -> RedirectResponse | None:
    """إن كان المستخدم كيوسك مغسلة بلا عامل مسجّل → توجيه لشاشة الرقم السري."""
    if not requires_laundry_pin(user):
        return None
    emp_id = session_laundry_employee_id(request)
    if emp_id is None:
        return RedirectResponse("/laundry/pin", status_code=302)
    emp = db.get(Employee, emp_id)
    if emp is None or emp.status != EmployeeStatus.ACTIVE or not _employee_is_laundry(emp):
        clear_laundry_operator_session(request)
        return RedirectResponse("/laundry/pin", status_code=302)
    # أبقِ الاسم محدّثاً
    set_laundry_operator_session(request, emp)
    return None

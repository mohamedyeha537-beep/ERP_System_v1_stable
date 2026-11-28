"""سلفة الموظف لا تُقبل إلا إذا كان الاسم موظفاً مسجّلاً يمكن خصمها من راتبه."""
from __future__ import annotations

import re

UNKNOWN_EMPLOYEE_ADVANCE = (
    "لا يمكن تسجيل السلفة: الموظف المذكور غير موجود في المنظومة، "
    "ولن تُخصم من أي راتب. اختر موظفاً مسجّلاً من صفحة السلف."
)
AMBIGUOUS_EMPLOYEE_ADVANCE = (
    "اسم السلفة يطابق أكثر من موظف. اختر الموظف من صفحة السلف."
)


class AdvanceNameAmbiguous(Exception):
    pass


_NOT_AN_ADVANCE_CATEGORY = ("راتب", "رواتب", "مكافأ", "صرف موظف", "عجز", "استرداد محفظة")


def looks_like_employee_advance(
    category: str | None,
    supplier: str | None,
    note: str | None,
) -> bool:
    cat = category or ""
    if "سلف" in cat:
        return True
    if any(mark in cat for mark in _NOT_AN_ADVANCE_CATEGORY):
        return False
    blob = " ".join(part for part in (supplier, note) if part)
    return "سلف" in blob


def _squash(raw: str | None) -> str:
    return re.sub(r"\s+", " ", (raw or "").strip()).casefold()


def match_advance_employee(
    employees: list[tuple[int, str]],
    supplier: str | None,
    note: str | None,
) -> int | None:
    """يرجع رقم الموظف إذا طابق الاسم بالكامل. None إذا لم يُوجد."""
    texts = [text for text in (_squash(supplier), _squash(note)) if text]
    prepared = [
        (int(emp_id), norm)
        for emp_id, name in employees
        if (norm := _squash(name)) and len(norm) >= 2
    ]
    exact: list[int] = []
    for emp_id, norm in prepared:
        if any(text == norm for text in texts):
            exact.append(emp_id)
    exact = list(dict.fromkeys(exact))
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise AdvanceNameAmbiguous(AMBIGUOUS_EMPLOYEE_ADVANCE)
    contained: list[tuple[int, str]] = []
    for emp_id, norm in prepared:
        if any(norm in text for text in texts):
            contained.append((emp_id, norm))
    kept: list[int] = []
    for emp_id, norm in contained:
        nested = any(norm != other and norm in other for _, other in contained)
        if not nested:
            kept.append(emp_id)
    kept = list(dict.fromkeys(kept))
    if len(kept) > 1:
        raise AdvanceNameAmbiguous(AMBIGUOUS_EMPLOYEE_ADVANCE)
    if len(kept) == 1:
        return kept[0]
    return None


def active_employee_id_for_advance(db, supplier: str | None, note: str | None) -> int | None:
    from sqlalchemy import select

    from modules.hr.models import Employee, EmployeeStatus

    rows = db.execute(
        select(Employee.id, Employee.full_name_ar).where(
            Employee.status == EmployeeStatus.ACTIVE
        )
    ).all()
    return match_advance_employee(
        [(int(emp_id), str(name or "")) for emp_id, name in rows],
        supplier,
        note,
    )

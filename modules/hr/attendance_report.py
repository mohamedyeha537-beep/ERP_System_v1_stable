"""فترة تقرير الحضور: كل الموظفين أو موظف واحد، بمدى أوسع من آخر 30 يوماً."""
from __future__ import annotations

from datetime import date, datetime, timedelta


DEFAULT_REPORT_DAYS = 180


def parse_report_dates(
    att_from: str | None,
    att_to: str | None,
    *,
    today: date,
    default_days: int = DEFAULT_REPORT_DAYS,
) -> tuple[date, date]:
    """تعيد تاريخ البداية والنهاية شاملين. القيمة الناقصة أو غير الصالحة تُستبدل بالافتراضي."""
    start = _parse_date(att_from) or (today - timedelta(days=default_days))
    end = _parse_date(att_to) or today
    if end < start:
        start, end = end, start
    return start, end


def resolve_report_employee_id(
    employee_id: int | None,
    att_employee: str | None,
) -> int | None:
    """فراغ أو صفر يعني كل الموظفين. رقم الرابط المباشر يبقى مقدماً على حقل النموذج."""
    if employee_id:
        return employee_id
    raw = (att_employee or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value or None


def _parse_date(raw: str | None) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None

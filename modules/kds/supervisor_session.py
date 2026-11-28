"""جلسة مشرف على شاشة KDS — رفض/تحرير بعد إدخال PIN."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from starlette.requests import Request

KDS_SUPERVISOR_TTL_MINUTES = 20
_SESSION_UNTIL = "kds_supervisor_until"
_SESSION_NAME = "kds_supervisor_name"
_SESSION_EMP_ID = "kds_supervisor_employee_id"


def _parse_until(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def kds_supervisor_unlocked(request: Request) -> bool:
    until = _parse_until(request.session.get(_SESSION_UNTIL))
    if until is None:
        return False
    return until > datetime.now(timezone.utc)


def kds_supervisor_label(request: Request) -> str:
    if not kds_supervisor_unlocked(request):
        return ""
    return str(request.session.get(_SESSION_NAME) or "").strip()


def unlock_kds_supervisor(
    request: Request,
    *,
    employee_id: int,
    display_name: str,
    ttl_minutes: int = KDS_SUPERVISOR_TTL_MINUTES,
) -> None:
    until = datetime.now(timezone.utc) + timedelta(minutes=max(1, int(ttl_minutes)))
    request.session[_SESSION_UNTIL] = until.isoformat()
    request.session[_SESSION_EMP_ID] = int(employee_id)
    request.session[_SESSION_NAME] = (display_name or "").strip()[:80]


def lock_kds_supervisor(request: Request) -> None:
    request.session.pop(_SESSION_UNTIL, None)
    request.session.pop(_SESSION_EMP_ID, None)
    request.session.pop(_SESSION_NAME, None)

"""نطاق أقسام شاشة المطبخ لكل مستخدم — يحدّده الأدمن من صفحة المستخدمين."""
from __future__ import annotations

from typing import Iterable

from modules.platform.business_domain import is_system_admin

# مفاتيح: sec:{id} لأقسام الطباعة/الشاشة، dept:{id} لأقسام التجهيز
STATION_SEC = "sec"
STATION_DEPT = "dept"


def parse_kds_stations(raw: str | None) -> frozenset[str]:
    text = (raw or "").strip()
    if not text:
        return frozenset()
    out: set[str] = set()
    for part in text.replace(";", ",").split(","):
        key = normalize_station_key(part)
        if key:
            out.add(key)
    return frozenset(out)


def normalize_station_key(raw: str | None) -> str | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    if ":" not in text:
        return None
    kind, _, rest = text.partition(":")
    kind = kind.strip()
    rest = rest.strip()
    if kind not in (STATION_SEC, STATION_DEPT):
        return None
    if not rest.isdigit():
        return None
    return f"{kind}:{int(rest)}"


def dump_kds_stations(keys: Iterable[str] | None) -> str:
    cleaned = sorted({k for k in (normalize_station_key(x) for x in (keys or [])) if k})
    return ",".join(cleaned)


def user_kds_station_keys(user) -> frozenset[str] | None:
    """None = بلا تقييد محطات (يُستخدم kds_scope الخشن). frozenset = فقط هذه المحطات."""
    if user is None or is_system_admin(user):
        return None
    keys = parse_kds_stations(getattr(user, "kds_stations", None))
    return keys if keys else None


def station_key_for_section(section_id: int) -> str:
    return f"{STATION_SEC}:{int(section_id)}"


def station_key_for_department(department_id: int) -> str:
    return f"{STATION_DEPT}:{int(department_id)}"


def section_in_stations(keys: frozenset[str], section_id: int | None) -> bool:
    if section_id is None:
        return False
    return station_key_for_section(section_id) in keys


def department_in_stations(keys: frozenset[str], department_id: int | None) -> bool:
    if department_id is None:
        return False
    return station_key_for_department(department_id) in keys

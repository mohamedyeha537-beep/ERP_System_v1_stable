"""فئات ما تتحمّله الشركة عند التسجيل على حسابها — قابلة للتعديل من إعدادات الحجز.

الافتراضي: إقامة · خسائر/تلفيات · المطعم · مغسلة.
عند الحجز تُعرض كخيارات (مفعّلة افتراضياً)؛ إلغاء التفعيل → المطالبة على النزيل.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from modules.settings.service import get_setting, set_setting

SETTING_KEY = "hotel_company_cost_categories"

# service_code من allocate_charge / infer_service_code → فئة
DEFAULT_CATEGORIES: list[dict[str, Any]] = [
    {
        "code": "ACCOMMODATION",
        "name_ar": "الإقامة",
        "service_codes": ["ACCOMMODATION", "LATE_CHECKOUT", "EARLY_CHECKIN", "EXTRA_BED"],
        "sort_order": 1,
        "is_active": True,
    },
    {
        "code": "DAMAGES",
        "name_ar": "الخسائر والتلفيات",
        "service_codes": ["DAMAGE", "VIOLATION"],
        "sort_order": 2,
        "is_active": True,
    },
    {
        "code": "MEALS",
        "name_ar": "المطعم",
        "service_codes": [
            "BREAKFAST",
            "LUNCH",
            "DINNER",
            "POS_RESTAURANT",
            "MINI_BAR",
        ],
        "sort_order": 3,
        "is_active": True,
    },
    {
        "code": "LAUNDRY",
        "name_ar": "المغسلة",
        "service_codes": ["LAUNDRY"],
        "sort_order": 4,
        "is_active": True,
    },
]


@dataclass(frozen=True)
class CompanyCostCategory:
    code: str
    name_ar: str
    service_codes: tuple[str, ...]
    sort_order: int
    is_active: bool


def _norm_code(raw: str | None) -> str:
    return (raw or "").strip().upper().replace(" ", "_")


def _parse_list(raw: str | None) -> list[dict[str, Any]]:
    if not (raw or "").strip():
        return [dict(x) for x in DEFAULT_CATEGORIES]
    try:
        data = json.loads(raw)
    except Exception:
        return [dict(x) for x in DEFAULT_CATEGORIES]
    if not isinstance(data, list) or not data:
        return [dict(x) for x in DEFAULT_CATEGORIES]
    out: list[dict[str, Any]] = []
    for i, row in enumerate(data):
        if not isinstance(row, dict):
            continue
        code = _norm_code(str(row.get("code") or ""))
        name = (str(row.get("name_ar") or "")).strip()
        if not code or not name:
            continue
        # تسمية قديمة محفوظة في الإعدادات
        if code == "MEALS" and name in ("الوجبات", "وجبات"):
            name = "المطعم"
        sc_raw = row.get("service_codes") or []
        if isinstance(sc_raw, str):
            sc_list = [x.strip() for x in sc_raw.replace(",", " ").split() if x.strip()]
        else:
            sc_list = [str(x).strip() for x in sc_raw if str(x).strip()]
        sc = tuple(_norm_code(x) for x in sc_list if _norm_code(x))
        if not sc:
            sc = (code,)
        out.append(
            {
                "code": code,
                "name_ar": name[:120],
                "service_codes": list(sc),
                "sort_order": int(row.get("sort_order") or (i + 1)),
                "is_active": bool(row.get("is_active", True)),
            }
        )
    return out or [dict(x) for x in DEFAULT_CATEGORIES]


def list_company_cost_categories(
    db: Session, *, active_only: bool = False
) -> list[CompanyCostCategory]:
    rows = _parse_list(get_setting(db, SETTING_KEY, ""))
    rows.sort(key=lambda r: (int(r.get("sort_order") or 0), r.get("code") or ""))
    out: list[CompanyCostCategory] = []
    for r in rows:
        if active_only and not r.get("is_active", True):
            continue
        out.append(
            CompanyCostCategory(
                code=str(r["code"]),
                name_ar=str(r["name_ar"]),
                service_codes=tuple(r["service_codes"]),
                sort_order=int(r["sort_order"]),
                is_active=bool(r.get("is_active", True)),
            )
        )
    return out


def save_company_cost_categories(db: Session, rows: list[dict[str, Any]]) -> None:
    cleaned = _parse_list(json.dumps(rows, ensure_ascii=False))
    set_setting(db, SETTING_KEY, json.dumps(cleaned, ensure_ascii=False))


def default_covered_codes(db: Session) -> list[str]:
    return [c.code for c in list_company_cost_categories(db, active_only=True)]


def parse_covered_codes(raw: str | list | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [_norm_code(str(x)) for x in raw if _norm_code(str(x))]
    s = str(raw).strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            data = json.loads(s)
            if isinstance(data, list):
                return [_norm_code(str(x)) for x in data if _norm_code(str(x))]
        except Exception:
            pass
    return [_norm_code(x) for x in s.replace(",", " ").split() if _norm_code(x)]


def dumps_covered_codes(codes: list[str] | None) -> str | None:
    cleaned = parse_covered_codes(codes)
    if not cleaned:
        return None
    return json.dumps(cleaned, ensure_ascii=False)


def category_code_for_service(db: Session, service_code: str) -> str | None:
    """يربط كود الخدمة (ACCOMMODATION/LAUNDRY/…) بفئة الإعدادات."""
    code = _norm_code(service_code)
    if not code:
        return None
    for cat in list_company_cost_categories(db, active_only=True):
        if code == cat.code or code in cat.service_codes:
            return cat.code
    return None


def company_covers_service(
    db: Session,
    *,
    covered_codes: list[str] | str | None,
    service_code: str,
) -> bool:
    covered = set(parse_covered_codes(covered_codes))
    if not covered:
        return False
    cat = category_code_for_service(db, service_code)
    if cat and cat in covered:
        return True
    # تطابق مباشر إن خُزّن كود الخدمة نفسه
    return _norm_code(service_code) in covered


def booking_covered_codes(booking) -> list[str]:
    raw = getattr(booking, "company_covered_codes", None)
    codes = parse_covered_codes(raw)
    if codes:
        return codes
    # توافق قديم: stay_payer / extras_payer
    stay = (getattr(booking, "stay_payer", None) or "").strip().upper()
    extras = (getattr(booking, "extras_payer", None) or "").strip().upper()
    out: list[str] = []
    if stay == "COMPANY":
        out.append("ACCOMMODATION")
    if extras == "COMPANY":
        out.extend(["MEALS", "LAUNDRY", "DAMAGES"])
    return out


def company_covers_extras(booking) -> bool:
    """هل تتحمّل الشركة المطعم/المغسلة/التلفيات على هذا الحجز؟"""
    extras = (getattr(booking, "extras_payer", None) or "").strip().upper()
    if extras == "COMPANY":
        return True
    covered = set(booking_covered_codes(booking))
    return bool(covered & {"MEALS", "LAUNDRY", "DAMAGES"})

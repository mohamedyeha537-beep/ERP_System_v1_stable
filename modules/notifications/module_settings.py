"""تفعيل/إيقاف مجموعات الإشعارات (الطلبات، المخزون، الموظفين، …)."""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from modules.settings.service import get_setting, set_setting

_SETTING_KEY = "notification_modules_disabled"

# الأخص أولاً ثم الأعم — module_for_event_key يعتمد ترتيب القائمة.
NOTIFICATION_MODULES: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "hotel_claims",
        "الفندق — مطالبات الرصيد والذمم",
        (
            "hotel.balance_claim",
            "hotel.night_payment_due",
            "hotel.company_balance_summary",
            "hotel.unpaid_service_added",
        ),
    ),
    (
        "hotel_ops",
        "الفندق — تنظيف / مغسلة / صيانة / تنبيهات تشغيل",
        (
            "hotel.room_cleaning",
            "hotel.room_maintenance",
            "hotel.laundry_",
            "hotel.auto_extend",
            "hotel.shift_",
        ),
    ),
    (
        "hotel_bookings",
        "الفندق — حجوزات وترحيب ومغادرة",
        ("hotel.",),
    ),
    ("orders", "المطعم — الطلبات والتوصيل", ("order.",)),
    ("kitchen", "المطعم — المطبخ", ("kitchen.",)),
    ("pos", "المطعم — نقطة البيع والجلسات", ("pos.", "shift.")),
    ("inventory", "المخزون والمشتريات", ("inventory.", "stock.")),
    ("treasury", "الخزينة والأرصدة", ("treasury.",)),
    ("loyalty", "الولاء والإحالات", ("loyalty.", "referral.")),
    ("customers", "العملاء", ("customer.",)),
    ("hr", "الموظفين (حضور/رواتب/سلف)", ("hr.",)),
]

# تجميع للواجهة: مفتاح مجموعة عرض → مفاتيح الوحدات
NOTIFICATION_MODULE_GROUPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("hotel", "الفندق", ("hotel_bookings", "hotel_claims", "hotel_ops")),
    ("restaurant", "المطعم", ("orders", "kitchen", "pos")),
    ("other", "أخرى", ("inventory", "treasury", "loyalty", "customers", "hr")),
]


def _load_disabled(db: Session) -> set[str]:
    raw = (get_setting(db, _SETTING_KEY) or "").strip()
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return set()
    if isinstance(data, list):
        disabled = {str(x).strip() for x in data if str(x).strip()}
    else:
        disabled = set()
    # ترقية: المفتاح القديم «hotel» يُوسَّع إلى كل وحدات الفندق
    if "hotel" in disabled:
        disabled.discard("hotel")
        disabled.update(("hotel_bookings", "hotel_claims", "hotel_ops"))
        _save_disabled(db, disabled)
    return disabled


def _save_disabled(db: Session, disabled: set[str]) -> None:
    set_setting(db, _SETTING_KEY, json.dumps(sorted(disabled), ensure_ascii=False))


def module_for_event_key(event_key: str) -> str | None:
    key = (event_key or "").strip()
    for mod_key, _label, prefixes in NOTIFICATION_MODULES:
        if any(key.startswith(p) for p in prefixes):
            return mod_key
    return None


def is_notification_module_enabled(db: Session, module_key: str) -> bool:
    key = (module_key or "").strip()
    if not key:
        return True
    return key not in _load_disabled(db)


def is_event_module_enabled(db: Session, event_key: str) -> bool:
    mod = module_for_event_key(event_key)
    if mod is None:
        return True
    return is_notification_module_enabled(db, mod)


def module_enabled_map(db: Session) -> dict[str, bool]:
    disabled = _load_disabled(db)
    return {k: k not in disabled for k, _l, _p in NOTIFICATION_MODULES}


def toggle_notification_module(db: Session, module_key: str) -> bool:
    key = (module_key or "").strip()
    valid = {k for k, _l, _p in NOTIFICATION_MODULES}
    if key not in valid:
        return True
    disabled = _load_disabled(db)
    if key in disabled:
        disabled.discard(key)
        enabled = True
    else:
        disabled.add(key)
        enabled = False
    _save_disabled(db, disabled)
    return enabled


def set_notification_module_enabled(db: Session, module_key: str, *, enabled: bool) -> bool:
    key = (module_key or "").strip()
    disabled = _load_disabled(db)
    if enabled:
        disabled.discard(key)
    else:
        disabled.add(key)
    _save_disabled(db, disabled)
    return enabled


def set_module_group_enabled(db: Session, group_key: str, *, enabled: bool) -> None:
    """تفعيل/إيقاف مجموعة كاملة (فندق أو مطعم) دفعة واحدة."""
    mods: tuple[str, ...] = ()
    for gkey, _label, children in NOTIFICATION_MODULE_GROUPS:
        if gkey == group_key:
            mods = children
            break
    for m in mods:
        set_notification_module_enabled(db, m, enabled=enabled)

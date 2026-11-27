"""إعداد نسخة الديسكتوب: قاعدة محلية وربط بسيرفر يختاره المستخدم."""

from __future__ import annotations

import secrets
from urllib.parse import urlparse

REFERENCE_TABLES = (
    "product_categories",
    "products",
    "hotel_room_types",
    "hotel_rooms",
    "hotel_laundry_items",
    "hotel_service_catalog",
    "hotel_rate_plans",
    "customers",
)

_MONEY_FIELDS = {
    ("customers", "wallet_balance"),
    ("customers", "points_balance"),
    ("customers", "total_spent"),
}

# حالة الإشغال تشغيلية على الجهاز المحلي — لا تُستبدل من لقطة الأسعار/المراجع
_ROOM_OPERATIONAL_FIELDS = frozenset({"physical_status", "guest_name"})


def validate_server_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError(
            "عنوان السيرفر يجب أن يكون رابطاً مثل https://baytak.baytak.ly "
            "(إنتاج) أو https://pos.baytak.ly (تجريب)"
        )
    if len(url) > 200 or any(ch.isspace() for ch in url):
        raise ValueError("عنوان السيرفر غير صالح.")
    return url


def validate_site_id(raw: str) -> str:
    text = (raw or "").strip() or "reception"
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    if not text or len(text) > 40 or any(ch not in allowed for ch in text):
        raise ValueError("اسم الجهاز: أحرف إنجليزية وأرقام وشرطة فقط، حتى 40 حرفاً.")
    return text


def validate_api_key(raw: str) -> str:
    key = (raw or "").strip()
    if len(key) < 16 or len(key) > 200:
        raise ValueError("مفتاح الربط قصير أو طويل. استخدم 16 حرفاً على الأقل.")
    if any(ch.isspace() for ch in key):
        raise ValueError("مفتاح الربط لا يحتوي مسافات.")
    return key


def new_api_key() -> str:
    return secrets.token_urlsafe(32)


def strip_money(table: str, row: dict) -> dict:
    """لا تنسخ أرصدة المحافظ مع بطاقة العميل حتى لا يُحسب المال مرتين."""
    cleaned = dict(row)
    for field in ("wallet_balance", "points_balance", "total_spent"):
        if (table, field) in _MONEY_FIELDS and field in cleaned:
            cleaned[field] = "0"
    return cleaned


def strip_operational_room_fields(row: dict) -> dict:
    """يحذف حالة الإشغال من صف الشقة حتى لا يعيد السحب النزلاء بعد المغادرة."""
    cleaned = dict(row)
    for field in _ROOM_OPERATIONAL_FIELDS:
        cleaned.pop(field, None)
    return cleaned


def strip_reference_row(table: str, row: dict) -> dict:
    cleaned = strip_money(table, row)
    if table == "hotel_rooms":
        cleaned = strip_operational_room_fields(cleaned)
    return cleaned


def render_desktop_env(
    *,
    server_url: str,
    site_id: str,
    api_key: str,
    admin_password: str,
    secret_key: str,
) -> str:
    server = validate_server_url(server_url)
    site = validate_site_id(site_id)
    key = validate_api_key(api_key)
    password = (admin_password or "").strip()
    if len(password) < 8:
        raise ValueError("كلمة دخول المدير المحلي 8 أحرف على الأقل.")
    if len(secret_key) < 32:
        raise ValueError("مفتاح الجلسة المحلي غير كافٍ.")
    lines = [
        "APP_ENV=desktop",
        "DATABASE_URL=sqlite:///./desktop/data/pos.db",
        "POS_PORT=8021",
        "POS_RELOAD=0",
        "POS_SKIP_STALE_KILL=1",
        "SEED_DEMO_USERS=false",
        "RUN_BACKGROUND_JOBS=true",
        f"SECRET_KEY={secret_key}",
        "DEFAULT_ADMIN_USERNAME=admin",
        f"DEFAULT_ADMIN_PASSWORD={password}",
        "SYNC_ENABLED=true",
        "SYNC_PULL_ENABLED=true",
        "SYNC_INTERVAL_SECONDS=30",
        "DESKTOP_BOOTSTRAP=true",
        f"SYNC_SITE_ID={site}",
        f"ONLINE_SYNC_URL={server}",
        f"ONLINE_SYNC_API_KEY={key}",
        "",
    ]
    return "\n".join(lines)

"""اختيار مفتاح TextMeBot حسب المجال (مطعم / فندق)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from modules.settings.service import get_setting

CHANNEL_RESTAURANT = "restaurant"
CHANNEL_HOTEL = "hotel"


def whatsapp_channel_for(
    event_type: str | None,
    meta: dict | None = None,
) -> str:
    """يُحدّد أي حساب واتساب (مطعم أو فندق) يُستخدم للإرسال."""
    meta = meta if isinstance(meta, dict) else {}
    forced = str(meta.get("whatsapp_channel") or "").strip().lower()
    if forced in (CHANNEL_HOTEL, CHANNEL_RESTAURANT):
        return forced

    dom = str(meta.get("audience_domain") or "").strip().lower()
    if dom == CHANNEL_HOTEL:
        return CHANNEL_HOTEL
    if dom == CHANNEL_RESTAURANT:
        return CHANNEL_RESTAURANT

    et = (event_type or "").strip().lower()
    if et.startswith("hotel."):
        return CHANNEL_HOTEL
    if et.startswith(
        (
            "pos.",
            "shop.",
            "order.",
            "loyalty.",
            "kitchen.",
            "referral.",
            "stock.",
            "inventory.",
            "treasury.",
        )
    ):
        return CHANNEL_RESTAURANT
    return CHANNEL_RESTAURANT


def textmebot_credentials(
    db: Session,
    *,
    event_type: str | None = None,
    meta: dict | None = None,
) -> tuple[str, str, str]:
    """(base_url, apikey, channel) — channel = restaurant | hotel."""
    channel = whatsapp_channel_for(event_type, meta)
    base_default = (
        get_setting(db, "messaging_textmebot_base_url", "http://api.textmebot.com/send.php")
        or "http://api.textmebot.com/send.php"
    ).strip()
    restaurant_key = (get_setting(db, "messaging_textmebot_apikey") or "").strip()
    hotel_key = (get_setting(db, "messaging_textmebot_apikey_hotel") or "").strip()
    hotel_base = (
        get_setting(db, "messaging_textmebot_base_url_hotel") or base_default
    ).strip() or base_default

    if channel == CHANNEL_HOTEL:
        return hotel_base, hotel_key, channel

    return base_default, restaurant_key, channel


def textmebot_channel_ready(db: Session, channel: str) -> bool:
    """هل مفتاح القناة المطلوبة (مطعم أو فندق) مُعدّ؟"""
    ch = (channel or "").strip().lower()
    if ch == CHANNEL_HOTEL:
        return bool((get_setting(db, "messaging_textmebot_apikey_hotel") or "").strip())
    return bool((get_setting(db, "messaging_textmebot_apikey") or "").strip())


def textmebot_missing_key_message(channel: str) -> str:
    ch = (channel or "").strip().lower()
    if ch == CHANNEL_HOTEL:
        return (
            "مفتاح TextMeBot للفندق غير مُعدّ — "
            "أضفه من إعدادات WhatsApp؛ لن تُرسل رسائل hotel.* بدونه"
        )
    return "مفتاح TextMeBot للمطعم غير مُعدّ"


def textmebot_ready(db: Session) -> bool:
    """هل يوجد مفتاح واحد على الأقل جاهز للإرسال؟"""
    restaurant = (get_setting(db, "messaging_textmebot_apikey") or "").strip()
    hotel = (get_setting(db, "messaging_textmebot_apikey_hotel") or "").strip()
    return bool(restaurant or hotel)

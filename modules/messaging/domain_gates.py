"""بوابات إرسال حسب المجال (فندق / مطعم) — مستقلة عن المزوّد TextMeBot أو n8n."""
from __future__ import annotations

from sqlalchemy.orm import Session

from modules.messaging.textmebot_config import (
    CHANNEL_HOTEL,
    CHANNEL_RESTAURANT,
    whatsapp_channel_for,
)
from modules.settings.service import get_bool

SETTING_HOTEL = "messaging_domain_hotel_enabled"
SETTING_RESTAURANT = "messaging_domain_restaurant_enabled"


def messaging_domain_hotel_enabled(db: Session) -> bool:
    return get_bool(db, SETTING_HOTEL, True)


def messaging_domain_restaurant_enabled(db: Session) -> bool:
    return get_bool(db, SETTING_RESTAURANT, True)


def domain_for_outbound(
    event_type: str | None,
    meta: dict | None = None,
) -> str:
    """restaurant | hotel — نفس منطق اختيار حساب واتساب."""
    return whatsapp_channel_for(event_type, meta)


def is_messaging_domain_enabled(
    db: Session,
    *,
    event_type: str | None = None,
    meta: dict | None = None,
    domain: str | None = None,
) -> bool:
    """هل يُسمح بالإرسال لهذا المجال؟ (المزوّد لا يغيّر هذا القرار)."""
    ch = (domain or domain_for_outbound(event_type, meta) or "").strip().lower()
    if ch == CHANNEL_HOTEL:
        return messaging_domain_hotel_enabled(db)
    if ch == CHANNEL_RESTAURANT:
        return messaging_domain_restaurant_enabled(db)
    return True


def domain_disabled_reason(
    db: Session,
    *,
    event_type: str | None = None,
    meta: dict | None = None,
) -> str | None:
    """سبب عربي إن كان المجال موقوفاً، وإلا None."""
    ch = domain_for_outbound(event_type, meta)
    if ch == CHANNEL_HOTEL and not messaging_domain_hotel_enabled(db):
        return (
            "إرسال رسائل الفندق متوقف من إعدادات المراسلة "
            "(المجال: فندق). المطعم يمكن أن يبقى يعمل."
        )
    if ch == CHANNEL_RESTAURANT and not messaging_domain_restaurant_enabled(db):
        return (
            "إرسال رسائل المطعم متوقف من إعدادات المراسلة "
            "(المجال: مطعم). الفندق يمكن أن يبقى يعمل."
        )
    return None

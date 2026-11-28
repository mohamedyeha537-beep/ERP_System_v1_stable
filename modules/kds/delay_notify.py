"""إعدادات تنبيه تأخر تجهيز المطبخ عبر واتساب."""
from __future__ import annotations

from sqlalchemy.orm import Session

from modules.settings.service import get_setting


SETTING_KITCHEN_DELAY_WHATSAPP_PHONE = "kitchen_delay_whatsapp_phone"


def kitchen_delay_notify_phone(db: Session) -> str:
    """رقم واتساب المشرف لتنبيه التأخير — مع احتياطي رقم المدير."""
    primary = (get_setting(db, SETTING_KITCHEN_DELAY_WHATSAPP_PHONE, "") or "").strip()
    if primary:
        return primary
    return (get_setting(db, "messaging_admin_phone", "") or "").strip()

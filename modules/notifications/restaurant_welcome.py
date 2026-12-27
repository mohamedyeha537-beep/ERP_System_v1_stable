"""ترحيب عميل المطعم الجديد — منيو عرض فقط + واتساب للاستفسار."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from modules.settings.service import get_setting, resolve_online_public_base_url


def _digits(raw: str | None) -> str:
    return re.sub(r"\D", "", raw or "")


def format_libya_phone_display(raw: str | None) -> str:
    """يعرض الرقم بشكل محلي 09… إن أمكن."""
    digits = _digits(raw)
    if not digits:
        return ""
    if digits.startswith("218") and len(digits) >= 12:
        return "0" + digits[3:12]
    if digits.startswith("0") and len(digits) >= 10:
        return digits[:10]
    if len(digits) == 9 and digits.startswith("9"):
        return "0" + digits
    return digits


def restaurant_contact_whatsapp_display(db: Session) -> str:
    """رقم واتساب التواصل للاستفسارات (مطعم)."""
    candidates = (
        get_setting(db, "restaurant_contact_whatsapp", "") or "",
        get_setting(db, "brand_shop_social_whatsapp", "") or "",
        get_setting(db, "shop_online_staff_phone", "") or "",
        get_setting(db, "pos_order_cancel_whatsapp_phone", "") or "",
        get_setting(db, "messaging_test_phone", "") or "",
        get_setting(db, "messaging_admin_phone", "") or "",
    )
    for raw in candidates:
        display = format_libya_phone_display(raw)
        if display:
            return display
        # رابط wa.me بلا تحويل محلي واضح
        digits = _digits(raw)
        if len(digits) >= 9:
            return format_libya_phone_display(digits) or digits
    return ""


def browse_menu_url_for_messages(db: Session) -> str:
    """رابط منيو التصفح العام (بدون سلة)."""
    from modules.order_qr.service import menu_browse_url

    base = resolve_online_public_base_url(db)
    if not base:
        return ""
    return menu_browse_url(base)


def restaurant_welcome_payload(db: Session, customer: Any) -> dict[str, Any]:
    contact = restaurant_contact_whatsapp_display(db)
    menu_url = browse_menu_url_for_messages(db)
    contact_line = ""
    if contact:
        contact_line = f"لأي استفسار تواصل معنا عبر واتساب:\n*{contact}*"
    menu_line = ""
    if menu_url:
        menu_line = f"تصفّح المنيو (عرض فقط — بدون سلة):\n{menu_url}"
    return {
        "customer_id": getattr(customer, "id", None),
        "customer_name": (getattr(customer, "name", None) or "") or "عميلنا",
        "phone": (getattr(customer, "phone", None) or "") or "",
        "menu_url": menu_url,
        "contact_whatsapp": contact,
        "contact_whatsapp_line": contact_line,
        "menu_line": menu_line,
    }

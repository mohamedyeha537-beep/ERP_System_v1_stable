"""وضع كاشير نقطة البيع: واجهة مقتصرة + رقم سري للجلسة."""
from __future__ import annotations

from modules.authz.models import User

# صلاحيات لا تُعتبر «كاشير نقطة بيع فقط» إن وُجدت
_NON_KIOSK_PERMISSIONS = frozenset(
    {
        "admin:settings",
        "admin:users",
        "catalog:write",
        "hr:manage",
        "hr:view",
        "payments:manage",
        "warehouses:manage",
        "purchases:manage",
        "purchases:invoices",
        "backup:manage",
        "reports:view",
        "inventory:view",
        "inventory:adjust",
        "sales:refund",
        "tables:manage",
        "kds:view",
        "delivery:manage",
        "integration:manage",
        "branding:manage",
        "alerts:manage",
    }
)


def user_permission_codes(user: User) -> set[str]:
    from modules.authz.service import user_permission_codes as _codes

    return _codes(user)


def requires_pos_pin(user: User | None) -> bool:
    """هل يجب إدخال الرقم السري قبل نقطة البيع؟ (كاشير فقط، وليس الأدمن)."""
    return is_cashier_kiosk_user(user)


def is_cashier_kiosk_user(user: User | None) -> bool:
    """مستخدم كاشير: لديه بيع ولا يملك صلاحيات إدارية أخرى."""
    if user is None:
        return False
    from modules.platform.business_domain import is_system_admin

    if is_system_admin(user):
        return False
    codes = user_permission_codes(user)
    if "sales:create" not in codes:
        return False
    # أي صلاحية إدارة/تشغيل واسعة → ليس كيوسك
    if codes & _NON_KIOSK_PERMISSIONS:
        return False
    if "admin:users" in codes or "admin:roles" in codes:
        return False
    return True


_LAUNDRY_KIOSK_ALLOWED = frozenset({"laundry:pos", "customers:view"})


def is_laundry_kiosk_user(user: User | None) -> bool:
    """موظف مغسلة فقط — بدون إدارة أصناف أو استقبال/أدمن."""
    if user is None:
        return False
    from modules.platform.business_domain import is_system_admin

    if is_system_admin(user):
        return False
    codes = user_permission_codes(user)
    if "laundry:pos" not in codes:
        return False
    if "laundry:manage" in codes:
        return False
    # أي صلاحية خارج المغسلة/عرض العملاء → ليس كيوسك مغسلة
    if codes - _LAUNDRY_KIOSK_ALLOWED:
        return False
    return True


def requires_laundry_pin(user: User | None) -> bool:
    """هل يجب إدخال الرقم السري قبل جلسة المغسلة؟"""
    return is_laundry_kiosk_user(user)


def laundry_kiosk_allowed_path(path: str) -> bool:
    if path.startswith("/static") or path.startswith("/uploads"):
        return True
    if path.startswith("/auth"):
        return True
    if path.startswith("/laundry"):
        return True
    if path.startswith("/pos/receipt/"):
        return True
    return False


_HOTEL_SHIFT_ADMIN_PERMISSIONS = frozenset(
    {
        "admin:users",
        "admin:roles",
        "admin:settings",
        "hotel:finance:close_day",
        "reports:view",
        "gl:manage",
    }
)


def requires_hotel_shift_pin(user: User | None) -> bool:
    """هل يجب إدخال الرقم السري قبل وردية الفندق؟ (موظف استقبال فقط)."""
    if user is None:
        return False
    from modules.platform.business_domain import is_hotel_scope_user, is_system_admin

    if is_system_admin(user):
        return False
    if not is_hotel_scope_user(user):
        return False
    codes = user_permission_codes(user)
    return not bool(codes & _HOTEL_SHIFT_ADMIN_PERMISSIONS)


def kiosk_allowed_path(path: str) -> bool:
    if path.startswith("/static"):
        return True
    if path.startswith("/uploads"):
        return True
    if path.startswith("/auth"):
        return True
    if path.startswith("/pos/treasury"):
        return False
    # لوحة التحكم الرئيسية (روابط سريعة) — بدون صفحات الإدارة
    if path in ("/", "", "/dashboard"):
        return True
    if path == "/pos" or path.startswith("/pos/"):
        return True
    return False

"""مدير المطعم: صلاحيات إدارة المطعم دون فندق أو مدير النظام."""
from __future__ import annotations

from types import SimpleNamespace

from modules.authz.domain_scope import (
    default_landing_path,
    domain_scope_redirect_path,
    restaurant_scope_allowed_path,
)
from modules.authz.permissions import (
    ADMIN_ROLE_NAME_AR,
    RESTAURANT_ADMIN_ROLE_NAME_AR,
    restaurant_admin_permission_codes,
)
from modules.authz.service import (
    actor_may_assign_role_names,
    actor_may_edit_user,
    restaurant_admin_visible_permission_codes,
)
from modules.platform.business_domain import (
    UserViewScope,
    can_use_admin_layout,
    get_user_view_scope,
    is_restaurant_admin,
    is_system_admin,
)


def _role(name: str, codes: set[str] | None = None):
    perms = [SimpleNamespace(code=c) for c in (codes or set())]
    return SimpleNamespace(name_ar=name, permissions=perms)


def _user(*, roles: list, view_scope: str = "restaurant", grants=None, denies=None):
    return SimpleNamespace(
        username="mostafa",
        view_scope=view_scope,
        roles=roles,
        permission_grants=list(grants or []),
        permission_denies=list(denies or []),
        is_admin=False,
    )


def _restaurant_admin_user():
    codes = set(restaurant_admin_permission_codes())
    return _user(roles=[_role(RESTAURANT_ADMIN_ROLE_NAME_AR, codes)])


def test_restaurant_admin_role_includes_ops_permissions() -> None:
    codes = set(restaurant_admin_permission_codes())
    for needed in (
        "sales:create",
        "reports:view",
        "inventory:view",
        "inventory:adjust",
        "warehouses:manage",
        "purchases:manage",
        "purchases:invoices",
        "catalog:write",
        "hr:view",
        "hr:manage",
        "hr:attendance",
        "admin:users",
        "admin:settings",
        "sales:refund",
        "sales:edit_invoice",
        "pos:admin_close_shift",
        "kds:view",
        "tables:manage",
        "delivery:manage",
        "customers:manage",
    ):
        assert needed in codes, needed


def test_restaurant_admin_role_excludes_hotel_and_system_danger() -> None:
    codes = set(restaurant_admin_permission_codes())
    for blocked in (
        "backup:manage",
        "admin:roles",
        "hotel:booking:view",
        "hotel:booking:manage",
        "hotel:rooms:manage",
        "hotel:housekeeping",
        "hotel:debts:view",
        "laundry:manage",
        "laundry:pos",
        "hotel:finance:close_day",
        "hotel:settle:transfer",
    ):
        assert blocked not in codes, blocked
    assert "hotel:charge" in codes
    assert "hotel:settle" in codes


def test_restaurant_admin_is_not_system_admin() -> None:
    user = _restaurant_admin_user()
    assert is_restaurant_admin(user) is True
    assert is_system_admin(user) is False
    assert can_use_admin_layout(user) is True
    assert get_user_view_scope(user) == UserViewScope.RESTAURANT


def test_restaurant_admin_forced_restaurant_scope_even_if_both() -> None:
    codes = set(restaurant_admin_permission_codes())
    user = _user(
        roles=[_role(RESTAURANT_ADMIN_ROLE_NAME_AR, codes)],
        view_scope="both",
    )
    assert get_user_view_scope(user) == UserViewScope.RESTAURANT


def test_restaurant_admin_can_open_restaurant_management_paths() -> None:
    for path in (
        "/",
        "/dashboard",
        "/pos",
        "/inventory",
        "/inventory/waste",
        "/admin/purchases",
        "/admin/suppliers",
        "/admin/purchase-orders",
        "/admin/warehouses",
        "/admin/employees",
        "/admin/attendance",
        "/admin/payroll",
        "/admin/shifts",
        "/admin/session-activity",
        "/reports",
        "/reports/sales",
        "/admin/users",
        "/admin/settings",
        "/admin/expenses",
        "/hotel/settle",
        "/catalog/products",
    ):
        assert restaurant_scope_allowed_path(path) is True, path


def test_restaurant_admin_blocked_from_hotel_and_backup() -> None:
    user = _restaurant_admin_user()
    assert restaurant_scope_allowed_path("/admin/hotel/bookings") is False
    assert restaurant_scope_allowed_path("/admin/hotel/dashboard") is False
    assert restaurant_scope_allowed_path("/laundry") is False
    assert restaurant_scope_allowed_path("/admin/backup") is False
    assert domain_scope_redirect_path(user, "/admin/hotel/bookings") == "/dashboard"
    assert domain_scope_redirect_path(user, "/admin/backup") == "/dashboard"
    assert domain_scope_redirect_path(user, "/inventory") is None
    assert domain_scope_redirect_path(user, "/admin/employees") is None
    assert default_landing_path(user) in ("/", "/dashboard")


def test_restaurant_admin_cannot_assign_system_or_hotel_roles() -> None:
    actor = _restaurant_admin_user()
    assert actor_may_assign_role_names(actor, ["كاشير", "موظف مطعم"]) is True
    assert actor_may_assign_role_names(actor, [RESTAURANT_ADMIN_ROLE_NAME_AR]) is True
    assert actor_may_assign_role_names(actor, [ADMIN_ROLE_NAME_AR]) is False
    assert actor_may_assign_role_names(actor, ["موظف فندق"]) is False
    assert actor_may_assign_role_names(actor, ["موظف مغسلة"]) is False


def test_restaurant_admin_cannot_edit_system_admin_account() -> None:
    actor = _restaurant_admin_user()
    admin = _user(roles=[_role(ADMIN_ROLE_NAME_AR, {"admin:users"})], view_scope="both")
    cashier = _user(roles=[_role("كاشير", {"sales:create"})], view_scope="restaurant")
    hotel = _user(roles=[_role("موظف فندق", {"hotel:booking:view"})], view_scope="hotel")
    assert actor_may_edit_user(actor, cashier) is True
    assert actor_may_edit_user(actor, admin) is False
    assert actor_may_edit_user(actor, hotel) is False


def test_restaurant_admin_permission_panel_hides_hotel_and_backup() -> None:
    visible = restaurant_admin_visible_permission_codes()
    assert "inventory:view" in visible
    assert "hr:manage" in visible
    assert "backup:manage" not in visible
    assert "hotel:booking:view" not in visible
    assert "admin:roles" not in visible

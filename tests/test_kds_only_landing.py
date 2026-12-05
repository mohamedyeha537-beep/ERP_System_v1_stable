"""مستخدم مطبخ فقط يهبط على KDS ولا يُوجَّه لنقطة البيع."""
from types import SimpleNamespace

from modules.authz.domain_scope import (
    default_landing_path,
    domain_scope_redirect_path,
    is_kds_only_user,
    kds_only_allowed_path,
)
from modules.authz.service import KDS_WORKER_ROLE_NAME_AR


def _user(*, role_name: str, codes: set[str] | None = None):
    role = SimpleNamespace(name_ar=role_name, permissions=[])
    return SimpleNamespace(roles=[role], permission_grants=[], permission_denies=[], _codes=codes or set())


def test_is_kds_only_user_by_role(monkeypatch):
    monkeypatch.setattr(
        "modules.authz.service.user_permission_codes",
        lambda u: getattr(u, "_codes", set()) or {"kds:view"},
    )
    assert is_kds_only_user(_user(role_name=KDS_WORKER_ROLE_NAME_AR)) is True
    assert is_kds_only_user(_user(role_name="كاشير", codes={"sales:create"})) is False


def test_kds_only_lands_on_kds(monkeypatch):
    monkeypatch.setattr(
        "modules.authz.service.user_permission_codes",
        lambda u: {"kds:view"},
    )
    monkeypatch.setattr(
        "modules.authz.capability.is_treasury_clerk_user",
        lambda u: False,
    )
    monkeypatch.setattr(
        "modules.authz.domain_scope.is_laundry_scope_user",
        lambda u: False,
    )
    monkeypatch.setattr(
        "modules.authz.domain_scope.lands_on_hotel_dashboard",
        lambda u: False,
    )
    monkeypatch.setattr(
        "modules.platform.business_domain.is_restaurant_scope_user",
        lambda u: True,
    )
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda u: False,
    )
    user = _user(role_name=KDS_WORKER_ROLE_NAME_AR, codes={"kds:view"})
    assert default_landing_path(user) == "/admin/kds"
    assert domain_scope_redirect_path(user, "/") == "/admin/kds"
    assert domain_scope_redirect_path(user, "/pos") == "/admin/kds"
    assert domain_scope_redirect_path(user, "/admin/kds") is None
    assert kds_only_allowed_path("/admin/kds/print/1") is True

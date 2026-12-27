"""أمين الخزينة ذو catalog:write يجب أن يصل لصفحات الأصناف والمخزون."""
from __future__ import annotations

from types import SimpleNamespace

from modules.authz.domain_scope import (
    domain_scope_redirect_path,
    treasury_clerk_allowed_path,
)
from modules.platform.business_domain import TREASURY_CLERK_ROLE_NAME_AR


def _clerk():
    role = SimpleNamespace(name_ar=TREASURY_CLERK_ROLE_NAME_AR, permissions=[])
    return SimpleNamespace(
        username="fathala",
        view_scope="restaurant",
        roles=[role],
        is_admin=False,
    )


def test_treasury_clerk_may_open_catalog_and_inventory() -> None:
    assert treasury_clerk_allowed_path("/catalog/products") is True
    assert treasury_clerk_allowed_path("/catalog/products/new") is True
    assert treasury_clerk_allowed_path("/catalog/categories") is True
    assert treasury_clerk_allowed_path("/catalog/import-export") is True
    assert treasury_clerk_allowed_path("/inventory") is True
    assert treasury_clerk_allowed_path("/inventory/products/12") is True
    assert treasury_clerk_allowed_path("/admin/suppliers") is True
    assert treasury_clerk_allowed_path("/admin/purchase-orders") is True
    assert treasury_clerk_allowed_path("/admin/warehouses") is True


def test_treasury_clerk_catalog_not_redirected_to_desk() -> None:
    user = _clerk()
    assert domain_scope_redirect_path(user, "/catalog/products") is None
    assert domain_scope_redirect_path(user, "/catalog/products/new") is None
    assert domain_scope_redirect_path(user, "/inventory") is None
    # ما زال يُمنع من نقطة البيع
    assert domain_scope_redirect_path(user, "/pos") == "/pos/treasury/desk"

"""تصحيح الجلسة: أدمن النظام وأمين الخزينة (مثل fathala)."""
from __future__ import annotations

from types import SimpleNamespace

from modules.authz.capability import can_reopen_closed_shift
from modules.authz.domain_scope import treasury_clerk_allowed_path
from modules.authz.permissions import POS_SHIFT_REOPEN, TREASURY_CLERK_ROLE_NAME_AR
from modules.authz.service import _TREASURY_CLERK_ROLE_PERMISSIONS
from modules.platform.business_domain import ADMIN_ROLE_NAME_AR


def _user(*, roles: list, username: str = "fathala"):
    return SimpleNamespace(
        username=username,
        roles=roles,
        is_admin=False,
        view_scope="both",
    )


def test_treasury_clerk_role_includes_shift_reopen_permission():
    assert POS_SHIFT_REOPEN in _TREASURY_CLERK_ROLE_PERMISSIONS


def test_treasury_clerk_may_post_reopen_draft_paths():
    assert treasury_clerk_allowed_path("/admin/hotel/shift/342/reopen-draft") is True
    assert treasury_clerk_allowed_path("/admin/hotel/shift/342/report") is True
    assert treasury_clerk_allowed_path("/pos/shift/331/reopen-draft") is True
    assert treasury_clerk_allowed_path("/reports/hotel-shifts/342/reopen-draft") is True


def test_admin_can_reopen_closed_shift():
    admin_role = SimpleNamespace(
        name_ar=ADMIN_ROLE_NAME_AR,
        permissions=[SimpleNamespace(code=POS_SHIFT_REOPEN)],
    )
    assert can_reopen_closed_shift(_user(roles=[admin_role], username="admin")) is True


def test_fathala_treasury_clerk_with_reopen_perm_can_correct_session():
    perm = SimpleNamespace(code=POS_SHIFT_REOPEN)
    clerk_role = SimpleNamespace(
        name_ar=TREASURY_CLERK_ROLE_NAME_AR,
        permissions=[perm],
    )
    assert can_reopen_closed_shift(_user(roles=[clerk_role], username="fathala")) is True


def test_clerk_without_reopen_cannot_correct_session():
    clerk_role = SimpleNamespace(
        name_ar=TREASURY_CLERK_ROLE_NAME_AR,
        permissions=[],
    )
    assert can_reopen_closed_shift(_user(roles=[clerk_role], username="fathala")) is False

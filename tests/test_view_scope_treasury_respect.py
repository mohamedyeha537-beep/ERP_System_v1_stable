"""نطاق الواجهة الصريح يُحترم حتى مع دور أمين خزينة."""
from __future__ import annotations

from types import SimpleNamespace

from modules.platform.business_domain import (
    TREASURY_CLERK_ROLE_NAME_AR,
    BusinessDomain,
    UserViewScope,
    ViewMode,
    can_switch_view_mode,
    effective_view_mode,
    get_user_view_scope,
    resolve_finance_domain,
)


def _treasury_user(*, view_scope: str, username: str = "fathala"):
    role = SimpleNamespace(name_ar=TREASURY_CLERK_ROLE_NAME_AR, permissions=[])
    return SimpleNamespace(
        username=username,
        view_scope=view_scope,
        roles=[role],
        is_admin=False,
    )


def test_treasury_role_honors_explicit_restaurant_scope() -> None:
    user = _treasury_user(view_scope=UserViewScope.RESTAURANT.value)
    assert get_user_view_scope(user) == UserViewScope.RESTAURANT


def test_treasury_role_defaults_both_when_scope_empty() -> None:
    user = _treasury_user(view_scope="", username="clerk")
    assert get_user_view_scope(user) == UserViewScope.BOTH


def test_treasury_restaurant_cannot_switch_to_hotel() -> None:
    user = _treasury_user(view_scope=UserViewScope.RESTAURANT.value)
    assert can_switch_view_mode(user) is False
    assert effective_view_mode(user, {"business_view_mode": "hotel"}) == ViewMode.RESTAURANT
    assert (
        resolve_finance_domain(user, {"business_view_mode": "hotel"})
        == BusinessDomain.RESTAURANT
    )


def test_treasury_both_can_switch_and_honor_session() -> None:
    user = _treasury_user(view_scope=UserViewScope.BOTH.value, username="khazina")
    assert can_switch_view_mode(user) is True
    assert effective_view_mode(user, {"business_view_mode": "hotel"}) == ViewMode.HOTEL
    assert (
        resolve_finance_domain(user, {"business_view_mode": "hotel"})
        == BusinessDomain.HOTEL
    )

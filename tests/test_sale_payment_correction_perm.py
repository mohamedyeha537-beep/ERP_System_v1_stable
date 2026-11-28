"""تصحيح وسيلة دفع الفاتورة كاش↔مصرف."""
from __future__ import annotations

from types import SimpleNamespace

from modules.sales.invoice_actions import user_can_correct_payment


def test_cashier_with_sales_create_can_correct_payment():
    user = SimpleNamespace(
        is_active=True,
        roles=[],
        _perm_codes={"sales:create"},
    )

    # monkey via stubbing user_has_permission path
    from modules.sales import invoice_actions as ia

    def _has(u, code):
        return code in getattr(u, "_perm_codes", set())

    orig = ia.user_has_permission
    ia.user_has_permission = _has  # type: ignore[assignment]
    try:
        assert user_can_correct_payment(user) is True
        user._perm_codes = set()
        assert user_can_correct_payment(user) is False
        user._perm_codes = {"sales:correct_payment"}
        assert user_can_correct_payment(user) is True
    finally:
        ia.user_has_permission = orig  # type: ignore[assignment]

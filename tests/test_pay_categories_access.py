"""صلاحية إدارة بنود المصروف لغير أدمن النظام عند امتلاك payments/purchases."""
from __future__ import annotations

import inspect

from modules.payments import pay_categories_router as mod


def test_pay_categories_perm_not_system_admin_only():
    src = inspect.getsource(mod)
    assert "is_system_admin" not in src
    assert "PAYMENTS_MANAGE" in src
    assert "PURCHASES_MANAGE" in src

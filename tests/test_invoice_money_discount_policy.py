"""تفعيل/إيقاف خصم فاتورة المشرف من إعدادات الأدمن — يظهر للكاشير مع تفويض."""
from __future__ import annotations

from types import SimpleNamespace

from modules.authz.permissions import SALES_CREATE, SALES_EDIT_INVOICE
from modules.sales.order_policy import (
    KEY_INVOICE_MONEY_DISCOUNT_ENABLED,
    OrderPolicy,
    invoice_money_discount_enabled,
    policy_from_form,
    user_can_apply_invoice_money_discount,
    user_can_see_invoice_money_discount,
)


class _FakeSettings:
    def __init__(self, values: dict[str, str]):
        self.values = dict(values)

    def get_bool(self, _db, key: str, default: bool = False) -> bool:
        raw = (self.values.get(key) or ("1" if default else "0")).strip().lower()
        return raw in ("1", "true", "yes", "on")


def _user_with_perms(*codes: str, uid: int = 7):
    return SimpleNamespace(
        id=uid,
        roles=[
            SimpleNamespace(
                permissions=[SimpleNamespace(code=c) for c in codes]
            )
        ],
        permission_grants=[],
        permission_denies=[],
    )


def test_policy_from_form_reads_invoice_money_discount_checkbox():
    on = policy_from_form({"invoice_money_discount_enabled": "on"})
    assert on.invoice_money_discount_enabled is True
    off = policy_from_form({})
    assert off.invoice_money_discount_enabled is False


def test_cashier_can_see_and_apply_discount_when_enabled(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "1"})
    monkeypatch.setattr(
        "modules.sales.order_policy.get_bool",
        store.get_bool,
    )
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: False,
    )
    user = _user_with_perms(SALES_CREATE)
    assert user_can_see_invoice_money_discount(user, db=object()) is True
    assert user_can_apply_invoice_money_discount(user, db=object()) is True

    store.values[KEY_INVOICE_MONEY_DISCOUNT_ENABLED] = "0"
    assert user_can_see_invoice_money_discount(user, db=object()) is False
    assert user_can_apply_invoice_money_discount(user, db=object()) is False


def test_invoice_editor_can_see_discount_when_enabled(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "1"})
    monkeypatch.setattr(
        "modules.sales.order_policy.get_bool",
        store.get_bool,
    )
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: False,
    )
    user = _user_with_perms(SALES_EDIT_INVOICE)
    assert user_can_see_invoice_money_discount(user, db=object()) is True
    assert user_can_apply_invoice_money_discount(user, db=object()) is True


def test_pos_supervisor_can_see_and_apply_discount_when_enabled(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "1"})
    monkeypatch.setattr("modules.sales.order_policy.get_bool", store.get_bool)
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: False,
    )
    monkeypatch.setattr(
        "modules.hr.service.get_employee_by_user_id",
        lambda _db, _uid: SimpleNamespace(is_pos_supervisor=True),
    )
    user = _user_with_perms(SALES_CREATE, uid=9)
    assert user_can_see_invoice_money_discount(user, db=object()) is True
    assert user_can_apply_invoice_money_discount(user, db=object()) is True


def test_user_without_pos_or_invoice_perm_cannot_see_discount(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "1"})
    monkeypatch.setattr("modules.sales.order_policy.get_bool", store.get_bool)
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: False,
    )
    user = _user_with_perms(uid=11)
    assert user_can_see_invoice_money_discount(user, db=object()) is False
    assert user_can_apply_invoice_money_discount(user, db=object()) is False


def test_system_admin_can_see_and_apply_when_enabled(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "1"})
    monkeypatch.setattr("modules.sales.order_policy.get_bool", store.get_bool)
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: True,
    )
    user = SimpleNamespace(id=1, roles=[], permission_grants=[], permission_denies=[])
    assert user_can_see_invoice_money_discount(user, db=object()) is True
    assert user_can_apply_invoice_money_discount(user, db=object()) is True

    store.values[KEY_INVOICE_MONEY_DISCOUNT_ENABLED] = "0"
    assert user_can_see_invoice_money_discount(user, db=object()) is False
    assert user_can_apply_invoice_money_discount(user, db=object()) is False


def test_invoice_money_discount_enabled_helper(monkeypatch):
    store = _FakeSettings({KEY_INVOICE_MONEY_DISCOUNT_ENABLED: "0"})
    monkeypatch.setattr("modules.sales.order_policy.get_bool", store.get_bool)
    assert invoice_money_discount_enabled(None) is False
    store.values[KEY_INVOICE_MONEY_DISCOUNT_ENABLED] = "1"
    assert invoice_money_discount_enabled(None) is True


def test_order_policy_dataclass_includes_discount_flag():
    p = OrderPolicy(invoice_money_discount_enabled=False)
    assert p.invoice_money_discount_enabled is False

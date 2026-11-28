"""محافظ قبض الكاشير تظهر في لوحة الخزينة حتى مع GL."""
from __future__ import annotations

from types import SimpleNamespace

from modules.payments.models import (
    MAIN_TREASURY_CASH_PM_NAME,
    PaymentMethodDomain,
    PaymentMethodKind,
)
from modules.payments.shift_handoff_service import is_pos_cashier_collection_wallet


def _pm(**kwargs):
    base = dict(
        is_active=True,
        can_receive=True,
        show_on_dashboard=False,
        business_domain=PaymentMethodDomain.RESTAURANT,
        name_ar="كاش",
        kind=PaymentMethodKind.CASH,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_is_pos_cashier_collection_wallet_flags():
    assert is_pos_cashier_collection_wallet(_pm(name_ar="كاش"))
    assert is_pos_cashier_collection_wallet(
        _pm(name_ar="توا", kind=PaymentMethodKind.BANK)
    )
    assert not is_pos_cashier_collection_wallet(
        _pm(name_ar="كاش", business_domain=PaymentMethodDomain.SHARED)
    )
    assert not is_pos_cashier_collection_wallet(
        _pm(
            name_ar=MAIN_TREASURY_CASH_PM_NAME,
            can_receive=False,
            business_domain=PaymentMethodDomain.RESTAURANT,
        )
    )
    assert not is_pos_cashier_collection_wallet(
        _pm(
            name_ar="استقبال الفندق — كاش",
            business_domain=PaymentMethodDomain.HOTEL,
        )
    )

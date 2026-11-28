"""فصل خزائن/حسابات المطعم عن الفندق — مع جسر تسوية الوجبات فقط."""
from __future__ import annotations

from modules.payments.models import (
    OWNER_EQUITY_CASH_PM_NAME,
    ROOM_SETTLE_CLEARING_PM_NAME,
    SUPPLIER_CREDIT_PM_NAME,
    PaymentMethodDomain,
)
from modules.platform.business_domain import (
    BusinessDomain,
    domain_record_visible,
    payment_method_visible_for_domain,
)


def test_hotel_mode_hides_restaurant_and_shared_cashiers():
    assert not payment_method_visible_for_domain(
        PaymentMethodDomain.RESTAURANT,
        filter_domain=BusinessDomain.HOTEL,
        pm_name="الخزينة الرئيسية — كاش",
    )
    assert not payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
        pm_name="كاش",
    )
    assert not payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
        pm_name="توا",
    )


def test_hotel_mode_keeps_hotel_and_meal_settle_bridge():
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.HOTEL,
        filter_domain=BusinessDomain.HOTEL,
        pm_name="خزينة الفندق — كاش",
    )
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
        pm_name=ROOM_SETTLE_CLEARING_PM_NAME,
    )
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
        pm_name=OWNER_EQUITY_CASH_PM_NAME,
    )
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
        pm_name=SUPPLIER_CREDIT_PM_NAME,
    )


def test_restaurant_mode_hides_hotel_wallets():
    assert not payment_method_visible_for_domain(
        PaymentMethodDomain.HOTEL,
        filter_domain=BusinessDomain.RESTAURANT,
        pm_name="خزينة الفندق — كاش",
    )
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.RESTAURANT,
        filter_domain=BusinessDomain.RESTAURANT,
        pm_name="الخزينة الرئيسية — كاش",
    )
    assert payment_method_visible_for_domain(
        PaymentMethodDomain.SHARED,
        filter_domain=BusinessDomain.RESTAURANT,
        pm_name=ROOM_SETTLE_CLEARING_PM_NAME,
    )


def test_gl_shared_parents_still_visible_via_domain_record():
    """سجلات GL المشتركة تبقى للهيكل؛ الفصل التشغيلي على أساليب الدفع."""
    assert domain_record_visible(
        BusinessDomain.SHARED,
        filter_domain=BusinessDomain.HOTEL,
    )
    assert not domain_record_visible(
        BusinessDomain.RESTAURANT,
        filter_domain=BusinessDomain.HOTEL,
    )

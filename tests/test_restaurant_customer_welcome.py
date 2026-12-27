"""ترحيب عميل المطعم الجديد: منيو عرض فقط + رقم واتساب للاستفسار."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.customers.models import CustomerBusinessDomain
from modules.notifications.hooks import emit_customer_created
from modules.notifications.seed import (
    CUSTOMER_CREATED_WELCOME_BODY,
    _is_customer_created_welcome_current,
)
from modules.notifications.restaurant_welcome import (
    browse_menu_url_for_messages,
    restaurant_contact_whatsapp_display,
    restaurant_welcome_payload,
)


def test_customer_created_welcome_body_has_menu_and_whatsapp():
    assert "{menu_url}" in CUSTOMER_CREATED_WELCOME_BODY
    assert "{contact_whatsapp}" in CUSTOMER_CREATED_WELCOME_BODY
    assert "بدون سلة" in CUSTOMER_CREATED_WELCOME_BODY or "عرض" in CUSTOMER_CREATED_WELCOME_BODY
    assert _is_customer_created_welcome_current(CUSTOMER_CREATED_WELCOME_BODY)


def test_restaurant_contact_falls_back_to_messaging_test_phone():
    db = MagicMock()

    def _get(db_, key, default=""):
        return {
            "brand_shop_social_whatsapp": "",
            "restaurant_contact_whatsapp": "",
            "shop_online_staff_phone": "",
            "messaging_test_phone": "0917122552",
            "messaging_admin_phone": "",
            "pos_order_cancel_whatsapp_phone": "",
        }.get(key, default)

    with patch(
        "modules.notifications.restaurant_welcome.get_setting", side_effect=_get
    ):
        assert restaurant_contact_whatsapp_display(db) == "0917122552"


def test_browse_menu_url_uses_online_base():
    db = MagicMock()
    with patch(
        "modules.notifications.restaurant_welcome.resolve_online_public_base_url",
        return_value="https://baytak.baytak.ly",
    ):
        assert browse_menu_url_for_messages(db) == "https://baytak.baytak.ly/menu"


def test_emit_customer_created_includes_menu_and_contact():
    db = MagicMock()
    customer = SimpleNamespace(
        id=42,
        name="سالم",
        phone="0930906478",
        business_domain=CustomerBusinessDomain.RESTAURANT,
    )
    with (
        patch(
            "modules.notifications.restaurant_welcome.browse_menu_url_for_messages",
            return_value="https://baytak.baytak.ly/menu",
        ),
        patch(
            "modules.notifications.restaurant_welcome.restaurant_contact_whatsapp_display",
            return_value="0917122552",
        ),
        patch("modules.notifications.hooks.emit_event_safe") as emit,
    ):
        emit_customer_created(db, customer)
    payload = emit.call_args.kwargs["payload"]
    assert payload["menu_url"] == "https://baytak.baytak.ly/menu"
    assert payload["contact_whatsapp"] == "0917122552"
    assert "0917122552" in payload["contact_whatsapp_line"]


def test_create_customer_emits_welcome_for_restaurant():
    from modules.customers import service as cust_svc

    db = MagicMock()
    created = SimpleNamespace(
        id=7,
        name="عميل",
        phone="0911111111",
        business_domain=CustomerBusinessDomain.RESTAURANT,
        is_active=True,
    )
    with (
        patch.object(cust_svc, "require_valid_phone", return_value="0911111111"),
        patch.object(cust_svc, "get_by_phone_any", return_value=None),
        patch.object(cust_svc, "require_customer_name", return_value="عميل"),
        patch.object(
            cust_svc, "parse_customer_domain", return_value=CustomerBusinessDomain.RESTAURANT
        ),
        patch("modules.customers.company_credit.apply_default_company_credit"),
        patch("modules.customers.referral_service.ensure_referral_code"),
        patch.object(cust_svc, "Customer", return_value=created),
        patch("modules.notifications.hooks.emit_customer_created") as emit,
    ):
        out = cust_svc.create_customer(db, phone="0911111111", name="عميل")
    assert out is created
    emit.assert_called_once()


def test_create_customer_skips_welcome_for_hotel_only():
    from modules.customers import service as cust_svc

    db = MagicMock()
    created = SimpleNamespace(
        id=8,
        name="نزيل",
        phone="0922222222",
        business_domain=CustomerBusinessDomain.HOTEL,
        is_active=True,
    )
    with (
        patch.object(cust_svc, "require_valid_phone", return_value="0922222222"),
        patch.object(cust_svc, "get_by_phone_any", return_value=None),
        patch.object(cust_svc, "require_customer_name", return_value="نزيل"),
        patch.object(
            cust_svc, "parse_customer_domain", return_value=CustomerBusinessDomain.HOTEL
        ),
        patch("modules.customers.company_credit.apply_default_company_credit"),
        patch("modules.customers.referral_service.ensure_referral_code"),
        patch.object(cust_svc, "Customer", return_value=created),
        patch("modules.notifications.hooks.emit_customer_created") as emit,
    ):
        cust_svc.create_customer(
            db,
            phone="0922222222",
            name="نزيل",
            business_domain=CustomerBusinessDomain.HOTEL,
        )
    emit.assert_not_called()


def test_restaurant_welcome_payload_shape():
    db = MagicMock()
    customer = SimpleNamespace(id=1, name="أ", phone="0930906478")
    with (
        patch(
            "modules.notifications.restaurant_welcome.browse_menu_url_for_messages",
            return_value="https://example.com/menu",
        ),
        patch(
            "modules.notifications.restaurant_welcome.restaurant_contact_whatsapp_display",
            return_value="0917122552",
        ),
    ):
        payload = restaurant_welcome_payload(db, customer)
    assert payload["menu_url"].endswith("/menu")
    assert payload["contact_whatsapp"] == "0917122552"

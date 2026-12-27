"""إشعارات نقاط الولاء تُرسل بجلسة خلفية حتى لا تُلغى بـ rollback الدفع."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_emit_loyalty_points_earned_uses_background_safe():
    from modules.notifications.hooks import emit_loyalty_points_earned

    db = MagicMock()
    customer = SimpleNamespace(
        id=42, name="عميل", phone="0912345678", points_balance=Decimal("100")
    )
    with (
        patch(
            "modules.notifications.hooks.emit_event_background_safe"
        ) as bg,
        patch(
            "modules.notifications.hooks.emit_event_safe"
        ) as sync,
        patch(
            "modules.customers.service.points_to_dinars",
            return_value=Decimal("10"),
        ),
        patch(
            "modules.customers.service.format_loyalty_points_display",
            side_effect=lambda x: str(int(Decimal(str(x)))),
        ),
        patch(
            "modules.customers.service.format_money_plain",
            side_effect=lambda x: str(x),
        ),
    ):
        emit_loyalty_points_earned(
            db, customer=customer, sale_id=99, points=Decimal("20")
        )
        bg.assert_called_once()
        sync.assert_not_called()
        kwargs = bg.call_args.kwargs
        assert kwargs["event_key"] == "loyalty.points_earned"
        assert kwargs["source_id"] == 99
        assert kwargs["payload"]["customer_id"] == 42
        assert kwargs["payload"]["phone"] == "0912345678"


def test_emit_loyalty_points_redeemed_uses_background_safe():
    from modules.notifications.hooks import emit_loyalty_points_redeemed

    db = MagicMock()
    customer = SimpleNamespace(
        id=7, name="نزيل", phone="0920000000", points_balance=Decimal("50")
    )
    with (
        patch(
            "modules.notifications.hooks.emit_event_background_safe"
        ) as bg,
        patch(
            "modules.customers.service.points_to_dinars",
            return_value=Decimal("5"),
        ),
        patch(
            "modules.customers.service.format_loyalty_points_display",
            side_effect=lambda x: str(int(Decimal(str(x)))),
        ),
        patch(
            "modules.customers.service.format_money_plain",
            side_effect=lambda x: str(x),
        ),
    ):
        emit_loyalty_points_redeemed(
            db,
            customer=customer,
            sale_id=11,
            points=Decimal("10"),
            earned=Decimal("3"),
        )
        bg.assert_called_once()
        assert bg.call_args.kwargs["event_key"] == "loyalty.points_redeemed"
        assert "earn_line" in bg.call_args.kwargs["payload"]

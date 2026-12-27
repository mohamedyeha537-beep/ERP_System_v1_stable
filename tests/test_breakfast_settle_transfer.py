"""إفطار يجب أن يمر عبر تحويل فندق→مطعم مثل وجبات الشقق."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from modules.hotel.service import HotelError, TreasuryTransferSplit


def test_apply_transfer_settle_breakfast_requires_transfer_rows() -> None:
    from modules.hotel import router_web as rw

    db = MagicMock()
    with patch(
        "modules.hotel.breakfast_settle.hotel_breakfast_included_enabled",
        return_value=True,
    ), patch(
        "modules.hotel.breakfast_settle.list_open_breakfast_charge_ids",
        return_value=[11, 12],
    ):
        with pytest.raises(HotelError, match="تحويل"):
            rw._apply_transfer_settle(
                db,
                charge_ids=[],
                settle_mode="breakfast",
                user_id=1,
                transfers=[],
                from_pm_id=None,
                user=SimpleNamespace(id=1),
                session={},
            )


def test_apply_transfer_settle_breakfast_passes_transfers() -> None:
    from modules.hotel import router_web as rw

    db = MagicMock()
    from decimal import Decimal

    xfers = [
        TreasuryTransferSplit(
            from_payment_method_id=5,
            to_payment_method_id=9,
            amount=Decimal("100.000"),
            bank_ref="REF-1",
        )
    ]
    with patch(
        "modules.hotel.breakfast_settle.hotel_breakfast_included_enabled",
        return_value=True,
    ), patch(
        "modules.hotel.breakfast_settle.list_open_breakfast_charge_ids",
        return_value=[11, 12],
    ), patch(
        "modules.hotel.restaurant_settle.list_settle_source_methods",
        return_value=[SimpleNamespace(id=5)],
    ), patch(
        "modules.hotel.restaurant_settle.list_restaurant_settle_targets",
        return_value=[SimpleNamespace(id=9)],
    ), patch(
        "modules.hotel.service.settle_charges_as_hotel_breakfast_cost",
        return_value=["ok"],
    ) as settle:
        out = rw._apply_transfer_settle(
            db,
            charge_ids=["11"],
            settle_mode="breakfast",
            user_id=7,
            transfers=xfers,
            from_pm_id=None,
            user=SimpleNamespace(id=7),
            session={},
        )
    assert out == ["ok"]
    kwargs = settle.call_args.kwargs
    assert kwargs["charge_ids"] == [11]
    assert kwargs["transfers"] is xfers
    assert kwargs["user_id"] == 7


def test_index_breakfast_template_has_transfer_panel() -> None:
    from pathlib import Path

    text = Path("app/templates/hotel_settle_index.html").read_text(encoding="utf-8")
    assert "settle_tab == 'breakfast'" in text
    # يجب أن تظهر لوحة التحويل للإفطار أيضاً (لا تُستثنى بالكامل)
    assert "تسوية المجموعة (تحويل فندق → مطعم)" in text
    assert 'value="breakfast"' in text
    assert "data-breakfast" in text


def test_room_breakfast_template_has_transfer_panel() -> None:
    from pathlib import Path

    text = Path("app/templates/hotel_settle_room.html").read_text(encoding="utf-8")
    assert "تسوية (تحويل فندق → مطعم)" in text
    assert 'value="breakfast"' in text
    assert "xfer_from_id" in text
    assert "xfer_to_id" in text
    assert "xfer_bank_ref" in text
    # لا يوجد زر إفطار بنقرة واحدة بدون تحويل
    assert "تأكيد تسوية الإفطار بتحويل فندق → مطعم؟" in text

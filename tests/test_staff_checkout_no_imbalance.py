"""الاستقبال لا يُغلق مغادرة تُنشئ رصيد صرف أو ديناً جديداً."""
from __future__ import annotations

import os
import uuid
from datetime import date
from decimal import Decimal

_DB_NAME = f"./tests/test_staff_checkout_guard_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")

from modules.hotel.departure_settlement import (  # noqa: E402
    DepartureSettlementPreview,
    staff_checkout_block_reason,
)


def _preview(*, refund: str = "0", due: str = "0") -> DepartureSettlementPreview:
    day = date(2026, 10, 17)
    return DepartureSettlementPreview(
        check_in=day,
        scheduled_check_out=day,
        actual_departure=day,
        booked_nights=1,
        stayed_nights=1,
        cancelled_nights=0,
        accommodation_booked=Decimal("390"),
        accommodation_actual=Decimal("390"),
        accommodation_saved=Decimal("0"),
        services_total=Decimal("0"),
        pos_total=Decimal("0"),
        discount=Decimal("0"),
        folio_total_booked=Decimal("390"),
        folio_total_actual=Decimal("390"),
        paid_amount=Decimal("390"),
        refund_due=Decimal(refund),
        balance_due=Decimal(due),
        is_early_departure=False,
        projected_folio_total=Decimal("390"),
        projected_refund_due=Decimal(refund),
        projected_balance_due=Decimal(due),
    )


def test_balanced_checkout_is_allowed_for_staff() -> None:
    assert staff_checkout_block_reason(_preview(), never_stayed=False) is None


def test_staff_cannot_create_payout_credit() -> None:
    reason = staff_checkout_block_reason(_preview(refund="390"), never_stayed=False)
    assert reason is not None
    assert "390" in reason
    assert "الخزينة" in reason
    assert "الإدارة" in reason


def test_staff_cannot_create_debt() -> None:
    reason = staff_checkout_block_reason(_preview(due="2539"), never_stayed=False)
    assert reason is not None
    assert "2539" in reason
    assert "دين" in reason
    assert "الإدارة" in reason


def test_staff_cannot_mark_never_stayed() -> None:
    reason = staff_checkout_block_reason(_preview(), never_stayed=True)
    assert reason is not None
    assert "لم يسكن" in reason
    assert "المدير" in reason

"""حد تصفير المطعم يقيد فترات التقارير ويخفي جسر الفندق."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from modules.platform.restaurant_accounting import (
    RESTAURANT_ACCOUNTING_START_SETTING,
    clamp_period_to_restaurant_accounting,
    mark_restaurant_accounting_reset,
)


def test_clamp_raises_start_to_accounting_day() -> None:
    db = MagicMock()
    tz = ZoneInfo("Africa/Tripoli")
    floor = date(2026, 12, 1)
    start = datetime(2026, 11, 1, 0, 0, tzinfo=tz)
    end = datetime(2026, 12, 9, 23, 59, tzinfo=tz)
    with patch(
        "modules.platform.restaurant_accounting.get_restaurant_accounting_start",
        return_value=floor,
    ), patch(
        "modules.platform.restaurant_accounting.ensure_restaurant_accounting_start",
        return_value=floor,
    ), patch(
        "modules.platform.restaurant_accounting._store_tz",
        return_value=tz,
    ):
        s2, e2, clamped = clamp_period_to_restaurant_accounting(db, start, end)
    assert clamped is True
    assert s2.date() == floor
    assert e2 == end


def test_mark_reset_writes_setting() -> None:
    db = MagicMock()
    with patch(
        "modules.platform.restaurant_accounting.set_setting"
    ) as setter, patch(
        "modules.platform.restaurant_accounting._store_tz",
        return_value=ZoneInfo("Africa/Tripoli"),
    ):
        day = mark_restaurant_accounting_reset(db, on=date(2026, 12, 5))
    assert day == date(2026, 12, 5)
    setter.assert_called_once()
    assert setter.call_args.args[1] == RESTAURANT_ACCOUNTING_START_SETTING
    assert setter.call_args.args[2] == "2026-12-05"


def test_gl_dashboard_skips_room_settlement_card() -> None:
    from pathlib import Path

    text = Path("modules/gl/dashboard.py").read_text(encoding="utf-8")
    assert 'acc.code == "1200"' in text
    assert "continue" in text
    assert "load_room_settlement_total" not in text


def test_backup_marks_restaurant_accounting_on_clear() -> None:
    from pathlib import Path

    text = Path("modules/backup/service.py").read_text(encoding="utf-8")
    assert "mark_restaurant_accounting_reset" in text


def test_resolve_period_for_finance_clamps_restaurant() -> None:
    from datetime import datetime
    from unittest.mock import MagicMock
    from zoneinfo import ZoneInfo

    from modules.platform.business_domain import BusinessDomain
    from modules.reporting import router_web as rw

    db = MagicMock()
    request = MagicMock()
    request.session = {}
    user = SimpleNamespace(id=1)
    tz = ZoneInfo("Africa/Tripoli")
    floor = date(2026, 12, 1)
    with patch(
        "modules.platform.business_domain.resolve_finance_domain",
        return_value=BusinessDomain.RESTAURANT,
    ), patch(
        "modules.platform.restaurant_accounting.get_restaurant_accounting_start",
        return_value=floor,
    ), patch(
        "modules.platform.restaurant_accounting.ensure_restaurant_accounting_start",
        return_value=floor,
    ), patch(
        "modules.platform.restaurant_accounting._store_tz",
        return_value=tz,
    ), patch.object(
        rw,
        "_resolve_period",
        return_value=(
            "custom",
            datetime(2026, 11, 1, tzinfo=tz),
            datetime(2026, 12, 9, tzinfo=tz),
        ),
    ):
        period, s, e, domain, clamped = rw._resolve_period_for_finance(
            db, request, user, "custom", "2026-11-01", "2026-12-09"
        )
    assert period == "custom"
    assert domain == BusinessDomain.RESTAURANT
    assert clamped is True
    assert s.date() == floor


def test_debts_page_shows_meal_claim_hides_hotel_booking_debts() -> None:
    """وضع المطعم: وجبات/إفطار ظاهرة للمطالبة — ذمم الحجوزات مخفية."""
    from pathlib import Path

    text = Path("app/templates/treasury/debts.html").read_text(encoding="utf-8")
    assert "_mode != 'restaurant'" in text
    assert "/admin/hotel/debts" in text
    assert "/hotel/settle" in text
    assert "وجبات الشقق / إفطار" in text
    assert "بدون ذمم حجوزات" in text


def test_treasury_desk_shows_meal_claim_in_restaurant_mode() -> None:
    from pathlib import Path

    text = Path("app/templates/treasury/desk.html").read_text(encoding="utf-8")
    assert "وجبات الشقق / إفطار" in text
    assert "/hotel/settle" in text
    assert "بلا ذمم فندق أو تسوية غرف" not in text

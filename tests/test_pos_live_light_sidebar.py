"""تخفيف /pos/live: بدون مركز الطلبات الثقيل + استعادة سرعة سريعة."""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.sales.order_policy import KEY_KDS_POLL
from modules.sales.pos_order_status import list_order_status_rows
from modules.sales.pos_speed_heal import HEAL_POLL_SEC, heal_pos_session_speed


def test_list_order_status_rows_light_skips_orders_hub() -> None:
    db = MagicMock()
    with patch(
        "modules.sales.pos_order_status.list_pos_shift_orders_hub"
    ) as hub, patch(
        "modules.sales.pos_order_status._list_order_status_rows_from_open_drafts",
        return_value=[],
    ) as light_fn:
        out = list_order_status_rows(
            db,
            pos_shift_id=1,
            user_id=9,
            light=True,
        )
        assert out == []
        light_fn.assert_called_once()
        hub.assert_not_called()


def test_list_order_status_rows_full_uses_hub_read_only() -> None:
    db = MagicMock()
    user = SimpleNamespace(id=9)
    db.get.return_value = user
    with patch(
        "modules.sales.pos_order_status.list_pos_shift_orders_hub",
        return_value=[],
    ) as hub, patch(
        "modules.sales.pos_order_status.load_order_policy",
        return_value=SimpleNamespace(kitchen_workflow_enabled=True),
    ):
        list_order_status_rows(db, pos_shift_id=1, user_id=9, light=False)
        assert hub.called
        kwargs = hub.call_args.kwargs
        assert kwargs.get("read_only") is True


def test_pos_live_poll_passes_light_sidebar() -> None:
    src = open("modules/sales/router_web.py", encoding="utf-8").read()
    assert "def pos_live_poll" in src
    # الاستطلاع التلقائي يجب أن يطلب السياق الخفيف
    assert "_pos_sidebar_ctx(db, user, request, sale, light=True)" in src


def test_cart_lines_ctx_light_still_loads_occupied_rooms() -> None:
    """/pos/live يستبدل عمود الشقق — لا يجوز تفريغ القائمة في الوضع الخفيف."""
    from modules.sales.router_web import _cart_lines_ctx

    db = MagicMock()
    request = MagicMock()
    request.session = {}
    room = SimpleNamespace(id=5, number="102", guest_name="نزيل")
    with patch("modules.sales.router_web._active_tables", return_value=[]), patch(
        "modules.sales.router_web._active_rooms", return_value=[room]
    ) as rooms_fn:
        ctx = _cart_lines_ctx(db, sale=None, request=request, light=True)
        rooms_fn.assert_called_once_with(db)
        assert ctx["rooms"] == [room]


def test_heal_pos_session_speed_sets_poll_and_clears_empty_drafts() -> None:
    db = MagicMock()
    with patch(
        "modules.sales.pos_speed_heal.set_setting"
    ) as set_setting, patch(
        "modules.sales.pos_speed_heal.cancel_all_empty_pos_drafts",
        return_value=3,
    ) as cancel, patch(
        "modules.sales.pos_speed_heal.get_int",
        return_value=15,
    ):
        result = heal_pos_session_speed(db)
        set_setting.assert_called_with(db, KEY_KDS_POLL, str(HEAL_POLL_SEC))
        cancel.assert_called_once_with(db)
        assert result["kds_poll_sec"] == HEAL_POLL_SEC
        assert result["cancelled_empty_drafts"] == 3
        assert result["prev_kds_poll_sec"] == 15


def test_heal_pos_session_speed_signature_is_stable() -> None:
    """واجهة الاستعادة ثابتة حتى يبقى السكربت/الزر يعملان بعد أي تعديل."""
    params = inspect.signature(heal_pos_session_speed).parameters
    assert "db" in params

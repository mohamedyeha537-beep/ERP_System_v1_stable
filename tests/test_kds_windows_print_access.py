"""طباعة ويندوز من KDS متاحة لعامل المطبخ المحدود مع بقاء طباعة الوكيل."""
import inspect

from modules.kds import router_web as kds_router


def test_print_ticket_not_blocked_for_limited_workers():
    src = inspect.getsource(kds_router.print_ticket)
    assert "_limited_kds_worker" not in src
    assert "_user_may_see_ticket" in src


def test_agent_print_route_still_exists():
    assert hasattr(kds_router, "agent_print_ticket")
    src = inspect.getsource(kds_router.agent_print_ticket)
    assert "reprint_ticket_via_agent" in src

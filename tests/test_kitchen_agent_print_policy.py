"""طباعة تذاكر المطبخ عبر الوكيل اختيارية — للشيف عبر الهاتف/بلوتوث."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.sales.order_policy import (
    KEY_KITCHEN_AGENT_PRINT,
    OrderPolicy,
    policy_from_form,
)


def test_policy_from_form_includes_kitchen_agent_print():
    on = policy_from_form({"kitchen_agent_print_enabled": "on"})
    assert on.kitchen_agent_print_enabled is True
    off = policy_from_form({"kitchen_agent_print_enabled": ""})
    assert off.kitchen_agent_print_enabled is False


def test_key_constant():
    assert KEY_KITCHEN_AGENT_PRINT == "pos_kitchen_agent_print_enabled"
    assert OrderPolicy().kitchen_agent_print_enabled is True


def test_department_enqueue_skipped_when_agent_print_off(monkeypatch):
    from modules.kds import service as kds_service

    monkeypatch.setattr(
        kds_service,
        "_kitchen_agent_print_enabled",
        lambda db: False,
    )
    calls = {"n": 0}

    def boom(*_a, **_k):
        calls["n"] += 1
        raise AssertionError("must not enqueue kitchen print")

    monkeypatch.setattr(kds_service, "enqueue_kitchen_ticket_print", boom)
    monkeypatch.setattr(kds_service, "enqueue_department_ticket_print", boom)

    ticket = SimpleNamespace(delivery_status=None, delivery_info=None, root_category_id=None)
    dept = SimpleNamespace(routing_mode="PRINT", name_ar="اختبار")
    kds_service._enqueue_department_kitchen_print(
        MagicMock(), ticket, SimpleNamespace(id=1), dept, []
    )
    assert calls["n"] == 0
    assert ticket.delivery_status == "SCREEN"


def test_supplement_and_void_respect_agent_print_flag(monkeypatch):
    from modules.kds import service as kds_service
    from modules.sales.order_policy import OrderPolicy

    monkeypatch.setattr(
        "modules.sales.order_policy.load_order_policy",
        lambda db: OrderPolicy(
            kitchen_workflow_enabled=True,
            kitchen_agent_print_enabled=False,
        ),
    )
    monkeypatch.setattr(
        "modules.sales.service.load_sale_with_lines",
        lambda db, sale_id: None,
    )
    assert kds_service.create_supplement_tickets_for_sale(MagicMock(), 1) == []
    assert (
        kds_service.create_void_kitchen_tickets(
            MagicMock(), SimpleNamespace(id=1), [], "اختبار"
        )
        == []
    )

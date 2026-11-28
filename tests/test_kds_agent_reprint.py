"""إعادة طباعة تذكرة KDS عبر وكيل الكمبيوتر (زر طباعة عادية)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def test_reprint_ticket_via_agent_enqueues_section_job(monkeypatch):
    from modules.kds import service as kds_service

    db = MagicMock()
    ticket = SimpleNamespace(
        id=11,
        sale_id=100,
        kitchen_section_id=5,
        delivery_status="SCREEN",
        delivery_info=None,
    )
    sale = SimpleNamespace(id=100)
    section = SimpleNamespace(id=5, name="مشويات", code="GRILL", is_active=True)
    job = SimpleNamespace(id=99)

    db.get.side_effect = lambda model, pk: {
        11: ticket,
        5: section,
    }.get(pk)

    monkeypatch.setattr(
        "modules.sales.service.load_sale_with_lines",
        lambda _db, sale_id: sale if sale_id == 100 else None,
    )
    monkeypatch.setattr(
        kds_service,
        "enqueue_kitchen_ticket_print",
        lambda _db, t, s, sec: job,
    )

    out = kds_service.reprint_ticket_via_agent(db, 11)
    assert out is job
    assert ticket.delivery_status == "PENDING_PRINT"
    assert "قائمة الانتظار" in (ticket.delivery_info or "")


def test_reprint_ticket_via_agent_missing_ticket():
    from modules.kds import service as kds_service

    db = MagicMock()
    db.get.return_value = None
    with pytest.raises(ValueError, match="التذكرة"):
        kds_service.reprint_ticket_via_agent(db, 999)


def test_reprint_ticket_via_agent_requires_section(monkeypatch):
    from modules.kds import service as kds_service

    db = MagicMock()
    ticket = SimpleNamespace(
        id=11,
        sale_id=100,
        kitchen_section_id=None,
        kitchen_department_id=None,
        root_category_id=None,
    )
    db.get.return_value = ticket
    monkeypatch.setattr(
        "modules.sales.service.load_sale_with_lines",
        lambda *_a, **_k: SimpleNamespace(id=100),
    )
    with pytest.raises(ValueError, match="قسم"):
        kds_service.reprint_ticket_via_agent(db, 11)

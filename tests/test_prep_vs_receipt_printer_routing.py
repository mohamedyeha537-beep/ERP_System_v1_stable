"""Route prep (أمر تجهيز) and final receipt to different printers."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.printing.models import PrintJobType, PrinterConnectionType
from modules.printing import service as printing_service


def _printer(pid: int, key: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=pid,
        name=name,
        code=key.upper(),
        connection_type=PrinterConnectionType.LOCAL_AGENT.value,
        agent_id=1,
        local_printer_key=key,
        paper_width=80,
        is_active=True,
        port=9100,
    )


def test_enqueue_receipt_print_uses_cashier_by_default(monkeypatch):
    cashier = _printer(1, "cashier", "طابعة الكاشير")
    prep = _printer(3, "grill", "طابعة المطبخ")
    created = {}

    monkeypatch.setattr(printing_service, "get_receipt_printer", lambda db, domain=None: cashier)
    monkeypatch.setattr(printing_service, "get_prep_printer", lambda db: prep)

    def fake_create(db, *, printer, job_type, text, kitchen_ticket_id=None, logo_url=None, image_b64=None):
        created["printer_id"] = printer.id
        created["key"] = printer.local_printer_key
        created["job_type"] = job_type
        job = MagicMock()
        job.id = 99
        return job

    monkeypatch.setattr(printing_service, "create_print_job", fake_create)
    job = printing_service.enqueue_receipt_print(MagicMock(), text="hello")
    assert job.id == 99
    assert created["printer_id"] == 1
    assert created["key"] == "cashier"
    assert created["job_type"] == PrintJobType.RECEIPT


def test_enqueue_receipt_print_for_prep_uses_kitchen_printer(monkeypatch):
    cashier = _printer(1, "cashier", "طابعة الكاشير")
    prep = _printer(3, "grill", "طابعة المطبخ")
    created = {}

    monkeypatch.setattr(printing_service, "get_receipt_printer", lambda db, domain=None: cashier)
    monkeypatch.setattr(printing_service, "get_prep_printer", lambda db: prep)

    def fake_create(db, *, printer, job_type, text, kitchen_ticket_id=None, logo_url=None, image_b64=None):
        created["printer_id"] = printer.id
        created["key"] = printer.local_printer_key
        job = MagicMock()
        job.id = 100
        return job

    monkeypatch.setattr(printing_service, "create_print_job", fake_create)
    job = printing_service.enqueue_receipt_print(MagicMock(), text="prep", for_prep=True)
    assert job.id == 100
    assert created["printer_id"] == 3
    assert created["key"] == "grill"


def test_get_prep_printer_falls_back_to_receipt_when_unset(monkeypatch):
    cashier = _printer(1, "cashier", "طابعة الكاشير")
    monkeypatch.setattr(
        printing_service, "get_receipt_printer", lambda db, domain=None: cashier
    )
    monkeypatch.setattr(
        printing_service, "_active_agent_or_tcp_printer", lambda db, pid: None
    )
    import modules.settings.service as settings_service

    monkeypatch.setattr(settings_service, "get_prep_printer_id", lambda db: 0)
    assert printing_service.get_prep_printer(MagicMock()) is cashier

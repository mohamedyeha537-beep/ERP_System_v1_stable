"""استلام الطلب يطبع عبر الوكيل مباشرة (بلا auto_winprint / نافذة ويندوز)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from fastapi.responses import RedirectResponse

from modules.kds.router_web import advance


def test_admin_kds_template_keeps_manual_print_buttons_without_auto_winprint():
    html = Path("app/templates/admin_kds.html").read_text(encoding="utf-8")
    assert "طباعة عادية" in html
    assert "طباعة ويندوز" in html
    assert "استلام + طباعة مباشرة" in html
    assert "auto_winprint_tid" not in html
    assert "data-print-on-receive" not in html
    assert "kds-advance-form" in html
    assert "طباعة مباشرة عبر الوكيل" in html or "وكيل الطباعة" in html


def test_admin_kds_advance_keeps_scroll_via_fetch():
    html = Path("app/templates/admin_kds.html").read_text(encoding="utf-8")
    assert "pos_kds_scroll_y" in html
    assert "restoreScroll" in html
    assert "saveScroll" in html
    assert "ev.preventDefault()" in html
    assert 'fetch(form.action' in html
    assert "بلا إعادة تحميل" in html or "لا تقفز الصفحة" in html


def test_kds_admin_chrome_gated_in_template():
    html = Path("app/templates/admin_kds.html").read_text(encoding="utf-8")
    assert "kds_admin_chrome" in html
    assert "كود مشرف (للرفض)" in html
    assert "أرشفة الطلبات المنفذة" in html


def test_show_kds_admin_chrome_admin_only():
    from types import SimpleNamespace

    from modules.kds.router_web import _show_kds_admin_chrome

    admin = SimpleNamespace(
        is_active=True,
        roles=[SimpleNamespace(name_ar="مدير النظام", name="admin")],
    )
    worker = SimpleNamespace(
        is_active=True,
        roles=[SimpleNamespace(name_ar="موظف مطبخ", name="kds")],
        kds_stations="sec:1",
    )
    restaurant_admin = SimpleNamespace(
        is_active=True,
        roles=[SimpleNamespace(name_ar="مدير المطعم", name="restaurant_admin")],
    )
    assert _show_kds_admin_chrome(admin) is True
    assert _show_kds_admin_chrome(restaurant_admin) is True
    assert _show_kds_admin_chrome(worker) is False


def test_advance_pending_enqueues_agent_print(monkeypatch):
    from modules.sales.models import TicketStatus

    ticket = MagicMock()
    ticket.status = TicketStatus.PENDING
    db = MagicMock()
    db.get.return_value = ticket
    request = MagicMock()
    request.query_params = {}
    user = MagicMock()
    calls: list[int] = []

    monkeypatch.setattr("modules.kds.router_web._ticket_allowed", lambda *a, **k: True)
    monkeypatch.setattr("modules.kds.router_web._kds_scope", lambda *_: None)
    monkeypatch.setattr("modules.kds.router_web._parse_section", lambda *_: ("all", None))
    monkeypatch.setattr("modules.kds.router_web._section_query", lambda *a, **k: "all")
    monkeypatch.setattr("modules.kds.router_web.advance_ticket", lambda *_a, **_k: ticket)
    monkeypatch.setattr(
        "modules.kds.router_web.reprint_ticket_via_agent",
        lambda _db, tid: calls.append(tid),
    )

    resp = advance(tid=42, db=db, request=request, user=user)
    assert isinstance(resp, RedirectResponse)
    loc = resp.headers.get("location") or ""
    assert "agent_print=ok" in loc
    assert "tid=42" in loc
    assert "auto_winprint_tid" not in loc
    assert calls == [42]


def test_advance_pending_agent_fail_still_advances(monkeypatch):
    from modules.sales.models import TicketStatus

    ticket = MagicMock()
    ticket.status = TicketStatus.PENDING
    db = MagicMock()
    db.get.return_value = ticket
    request = MagicMock()
    request.query_params = {}
    user = MagicMock()

    monkeypatch.setattr("modules.kds.router_web._ticket_allowed", lambda *a, **k: True)
    monkeypatch.setattr("modules.kds.router_web._kds_scope", lambda *_: None)
    monkeypatch.setattr("modules.kds.router_web._parse_section", lambda *_: ("all", None))
    monkeypatch.setattr("modules.kds.router_web._section_query", lambda *a, **k: "all")
    monkeypatch.setattr("modules.kds.router_web.advance_ticket", lambda *_a, **_k: ticket)

    def _boom(*_a, **_k):
        raise ValueError("تعذّرت الطباعة عبر الوكيل — تحقق من ربط القسم بطابعة")

    monkeypatch.setattr("modules.kds.router_web.reprint_ticket_via_agent", _boom)

    resp = advance(tid=9, db=db, request=request, user=user)
    assert isinstance(resp, RedirectResponse)
    loc = resp.headers.get("location") or ""
    assert "agent_print_err=" in loc
    assert "auto_winprint_tid" not in loc
    db.commit.assert_called()


def test_advance_in_progress_no_agent_print(monkeypatch):
    from modules.sales.models import TicketStatus

    ticket = MagicMock()
    ticket.status = TicketStatus.IN_PROGRESS
    db = MagicMock()
    db.get.return_value = ticket
    request = MagicMock()
    request.query_params = {}
    user = MagicMock()
    calls: list[int] = []

    monkeypatch.setattr("modules.kds.router_web._ticket_allowed", lambda *a, **k: True)
    monkeypatch.setattr("modules.kds.router_web._kds_scope", lambda *_: None)
    monkeypatch.setattr("modules.kds.router_web._parse_section", lambda *_: ("all", None))
    monkeypatch.setattr("modules.kds.router_web._section_query", lambda *a, **k: "all")
    monkeypatch.setattr("modules.kds.router_web.advance_ticket", lambda *_a, **_k: ticket)
    monkeypatch.setattr(
        "modules.kds.router_web.reprint_ticket_via_agent",
        lambda _db, tid: calls.append(tid),
    )

    resp = advance(tid=7, db=db, request=request, user=user)
    assert isinstance(resp, RedirectResponse)
    loc = resp.headers.get("location") or ""
    assert "agent_print" not in loc
    assert "auto_winprint_tid" not in loc
    assert calls == []

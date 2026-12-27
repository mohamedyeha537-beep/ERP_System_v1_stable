"""عامل شاشة المشروبات يجب أن يرى زر استلام الطلب على تذكرته."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

_DB_NAME = f"./tests/test_kds_drinks_receive_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["SYNC_ENABLED"] = "false"
os.environ["KDS_LIVE_BASE_URL"] = ""

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402

_TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "templates" / "admin_kds.html"


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def client():
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    os.environ["KDS_LIVE_BASE_URL"] = ""
    get_settings.cache_clear()
    _fresh_db()
    app = create_app()
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _login(client, username: str = "admin", password: str = "admin123") -> None:
    client.cookies.clear()
    r = client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _ensure_drinks_worker() -> None:
    from modules.authz.models import Role, User
    from modules.authz.service import KDS_WORKER_ROLE_NAME_AR, hash_password

    Session = get_session_factory()
    with Session() as db:
        role = db.query(Role).filter(Role.name_ar == KDS_WORKER_ROLE_NAME_AR).one()
        user = db.query(User).filter(User.username == "tawfiq_kds").one_or_none()
        if user is None:
            user = User(
                username="tawfiq_kds",
                password_hash=hash_password("drinks123"),
                is_active=True,
                view_scope="restaurant",
                kds_scope="CAFE",
                roles=[role],
            )
            db.add(user)
        else:
            user.password_hash = hash_password("drinks123")
            user.view_scope = "restaurant"
            user.kds_scope = "CAFE"
            user.roles = [role]
            user.is_active = True
        db.commit()


def _seed_pending_drinks_ticket() -> int:
    from sqlalchemy import select

    from modules.authz.models import User
    from modules.printing.models import KitchenSection
    from modules.sales.models import (
        KitchenTicket,
        Sale,
        SaleSource,
        SaleStatus,
        TicketStatus,
    )

    Session = get_session_factory()
    with Session() as db:
        admin = db.execute(select(User).limit(1)).scalar_one()
        drinks = db.execute(
            select(KitchenSection).where(KitchenSection.code == "DRINKS")
        ).scalar_one_or_none()
        if drinks is None:
            drinks = KitchenSection(name="مشروبات", code="DRINKS", is_active=True)
            db.add(drinks)
            db.flush()
        sale = Sale(
            status=SaleStatus.DRAFT,
            source=SaleSource.POS,
            total=Decimal("8.000"),
            created_by_id=admin.id,
            created_at=datetime.now(timezone.utc),
        )
        db.add(sale)
        db.flush()
        ticket = KitchenTicket(
            sale_id=sale.id,
            kitchen_section_id=drinks.id,
            status=TicketStatus.PENDING,
            routing_mode="SCREEN",
            delivery_status="PENDING",
        )
        db.add(ticket)
        db.commit()
        return int(ticket.id)


def test_kds_template_puts_receive_button_before_ticket_lines():
    html = _TEMPLATE.read_text(encoding="utf-8")
    ticket_idx = html.find('class="ticket ')
    assert ticket_idx != -1
    card = html[ticket_idx:]
    receive_idx = card.find("kds-advance-form")
    lines_idx = card.find("ticket-lines")
    assert receive_idx != -1
    assert lines_idx != -1
    assert receive_idx < lines_idx
    assert "استلام + طباعة مباشرة" in card or "استلام الطلب" in card


def test_kds_advance_fetch_requires_readable_kds_success_url():
    html = _TEMPLATE.read_text(encoding="utf-8")
    bind_idx = html.find("function bindAdvancePrintForms")
    assert bind_idx != -1
    bind_src = html[bind_idx : bind_idx + 2800]
    # المتصفح لا يقرأ Location مع redirect:manual (opaqueredirect)، لذلك نتبع التحويل ثم نفحص الرابط النهائي.
    assert 'redirect: "follow"' in bind_src or "redirect: 'follow'" in bind_src
    assert 'redirect: "manual"' not in bind_src
    assert "section" in bind_src
    assert "/admin/kds" in bind_src
    assert "agent_print" in bind_src
    assert "applyAdvanceUi" in bind_src
    assert "searchParams.get(\"section\")" in bind_src or "searchParams.get('section')" in bind_src


def test_kds_empty_sections_setup_link_is_admin_only():
    html = _TEMPLATE.read_text(encoding="utf-8")
    empty_idx = html.find("لا توجد أقسام مطبخ بعد")
    assert empty_idx != -1
    empty_src = html[empty_idx : empty_idx + 500]
    link_idx = empty_src.find("/admin/printing/sections")
    assert link_idx != -1
    before_link = empty_src[:link_idx]
    assert "kds_admin_chrome" in before_link
    assert "راجع الأدمن" in empty_src


def test_drinks_worker_sees_receive_button_on_pending_ticket(client):
    _ensure_drinks_worker()
    ticket_id = _seed_pending_drinks_ticket()
    _login(client, "tawfiq_kds", "drinks123")
    r = client.get("/admin/kds", follow_redirects=False)
    assert r.status_code == 200, r.headers.get("location")
    html = r.text
    assert f"/admin/kds/{ticket_id}/advance" in html
    assert "kds-advance-form" in html
    assert "استلام" in html
    assert "أرشفة الطلبات المنفذة" not in html
    assert "أقسام المطبخ" not in html
    assert "كيف ينقص العداد على الرئيسية؟" not in html


def test_admin_kds_still_shows_receive_and_admin_chrome(client):
    ticket_id = _seed_pending_drinks_ticket()
    _login(client)
    r = client.get("/admin/kds?section=all", follow_redirects=False)
    assert r.status_code == 200
    html = r.text
    assert f"/admin/kds/{ticket_id}/advance" in html
    assert "استلام" in html
    assert "أرشفة الطلبات المنفذة" in html

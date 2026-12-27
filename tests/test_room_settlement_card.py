"""
Regression tests: Restaurant-domain GL dashboard card for code 1200 must show
room-settlement operational outstanding total (not raw GL book balance) and link
to /hotel/settle in the KPI card template.

modules.hotel.settle_index.settlement_total(charges_by_room, unlinked_total)
aggregates all linked + unlinked outstanding rows into one Decimal.

gl_dashboard_treasury_cards for domain=RESTAURANT must:
  - set card.balance  = settlement_total result for code 1200
  - set card.gl_book_balance = GL book Decimal (retains book value, not None)
  Other domains and other 120x codes must not substitute balance.

Template _treasury_kpi_card_items.html must render Arabic label 'تسوية وجبات الغرف'
and link /hotel/settle for code 1200 when finance_domain='restaurant' + hotel:settle
perm; GL book link /admin/gl/accounts/ stays accessible for payments:manage.

RED tests before production: settlement_total ImportError, balance assertion,
gl_book_balance type assertion, Jinja label/link assertion.
GREEN guard tests (preserved behavior): other domains, other 120x codes.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from modules.gl.dashboard import gl_dashboard_treasury_cards
from modules.platform.business_domain import BusinessDomain

_TMPL = Path(__file__).resolve().parent.parent / "app" / "templates"
MOCK_SETTLE = Decimal("350.500")


# ── minimal per-function in-memory SQLite (no env changes) ──────────────────

def _db() -> Session:
    from infra.db import Base
    from infra.model_registry import import_all_models
    import_all_models()
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    return Session(eng)


def _seed(db: Session) -> None:
    from modules.gl.models import GlAccount, GlAccountType
    from modules.gl.service import GL_SETTING_ENABLED
    from modules.settings.service import set_setting
    from sqlalchemy import select
    set_setting(db, GL_SETTING_ENABLED, "true")
    if not db.scalar(select(GlAccount).where(GlAccount.code == "1200")):
        db.add(GlAccount(code="1200", name_ar="ذمم العملاء", account_type=GlAccountType.ASSET,
                         is_active=True, show_on_dashboard=True, sort_order=20,
                         business_domain="shared"))
    db.flush()


def _mock_load_settle(_db):
    ch = SimpleNamespace(outstanding=MOCK_SETTLE, can_settle=True, booking_id=1)
    return {1: [ch]}, {}, [], Decimal("0")


# ── settlement_total: new pure helper (ImportError = RED until implemented) ──

def test_settlement_total_empty_input():
    from modules.hotel.settle_index import settlement_total  # noqa: PLC0415
    assert settlement_total({}, Decimal("0")) == Decimal("0")


def test_settlement_total_aggregates_rooms_plus_unlinked():
    from modules.hotel.settle_index import settlement_total  # noqa: PLC0415
    rows = {
        1: [SimpleNamespace(outstanding=Decimal("100")), SimpleNamespace(outstanding=Decimal("50"))],
        2: [SimpleNamespace(outstanding=Decimal("80"))],
    }
    assert settlement_total(rows, Decimal("20.500")) == Decimal("250.500")


# ── 1200 card in restaurant domain (RED until gl_dashboard_treasury_cards enriched) ─

def test_1200_card_balance_is_operational_settle_total_in_restaurant():
    db = _db()
    with db:
        _seed(db)
        with patch("modules.hotel.settle_index.load_settle_index", _mock_load_settle):
            cards = gl_dashboard_treasury_cards(db, domain=BusinessDomain.RESTAURANT)
    card = next((c for c in cards if c.code == "1200"), None)
    assert card is not None, "code 1200 must appear for restaurant domain"
    assert card.balance == MOCK_SETTLE, (
        f"expected settle outstanding {MOCK_SETTLE}, got {card.balance} (probably raw GL zero)"
    )


def test_1200_card_gl_book_balance_is_decimal_in_restaurant():
    """gl_book_balance must be a Decimal (even zero) so template can display GL book value."""
    db = _db()
    with db:
        _seed(db)
        with patch("modules.hotel.settle_index.load_settle_index", _mock_load_settle):
            cards = gl_dashboard_treasury_cards(db, domain=BusinessDomain.RESTAURANT)
    card = next((c for c in cards if c.code == "1200"), None)
    assert card is not None
    assert isinstance(card.gl_book_balance, Decimal), (
        f"gl_book_balance must be Decimal, got {type(card.gl_book_balance).__name__}"
    )


# ── domain isolation guards (balance must NOT be substituted) ────────────────

@pytest.mark.parametrize("domain", [BusinessDomain.HOTEL, None])
def test_1200_not_substituted_outside_restaurant_domain(domain):
    db = _db()
    with db:
        _seed(db)
        with patch("modules.hotel.settle_index.load_settle_index", _mock_load_settle):
            cards = gl_dashboard_treasury_cards(db, domain=domain)
    card = next((c for c in cards if c.code == "1200"), None)
    if card is not None:
        assert card.balance != MOCK_SETTLE, (
            f"domain={domain}: 1200 must not receive settle total substitution"
        )


def test_1201_code_not_substituted_in_restaurant():
    from modules.gl.models import GlAccount, GlAccountType  # noqa: PLC0415
    from sqlalchemy import select  # noqa: PLC0415
    db = _db()
    with db:
        _seed(db)
        if not db.scalar(select(GlAccount).where(GlAccount.code == "1201")):
            db.add(GlAccount(code="1201", name_ar="ذمم فرعية", account_type=GlAccountType.ASSET,
                             is_active=True, show_on_dashboard=True, sort_order=21,
                             business_domain="shared"))
        db.flush()
        with patch("modules.hotel.settle_index.load_settle_index", _mock_load_settle):
            cards = gl_dashboard_treasury_cards(db, domain=BusinessDomain.RESTAURANT)
    card = next((c for c in cards if c.code == "1201"), None)
    if card is not None:
        assert card.balance != MOCK_SETTLE, "code 1201 must not receive settle total substitution"


# ── Jinja template: Arabic label + /hotel/settle link for 1200 restaurant ───

@pytest.mark.parametrize("view_meals,view_book", [(True, True), (True, False), (False, True), (False, False)])
def test_kpi_card_template_links_only_to_permitted_matching_totals(view_meals, view_book):
    from jinja2 import Environment, FileSystemLoader  # noqa: PLC0415
    env = Environment(loader=FileSystemLoader(str(_TMPL)))
    tmpl = env.get_template("_treasury_kpi_card_items.html")
    card = SimpleNamespace(code="1200", name_ar="ذمم العملاء", card_kind="ar",
                            balance=Decimal("350.500"), account_id=42,
                            wallet_pm_id=None, gl_book_balance=Decimal("0"))
    html = tmpl.render(
        cards=[card], finance_domain="restaurant",
        perm=lambda p: {"hotel:settle": view_meals, "payments:manage": view_book}.get(p, False),
        pos_reports_show_hotel_sections=lambda r: False,
        pos_reports_show_pos_sections=lambda r: True,
        request=None, pos_is_treasury_clerk=lambda r: False,
    )
    assert "تسوية وجبات الغرف" in html, "Template must show Arabic label for 1200 room-settle"
    assert ('href="/hotel/settle"' in html) == view_meals
    assert ('href="/admin/gl/accounts/42"' in html) == view_book
    assert "350.500" in html
    assert "/reports/receivables" not in html

"""طلب الموقع يبقى ظاهراً في جلسة البيع حتى يتصرف الموظف."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest

_DB_NAME = f"./tests/test_pos_web_order_stays_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["SYNC_ENABLED"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402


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
    _fresh_db()
    app = create_app()
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _csrf(client, path: str) -> str:
    import re

    page = client.get(path, follow_redirects=True)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token:
        return token.group(1)
    meta = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
    assert meta, f"csrf missing on {path}"
    return meta.group(1)


def _login(client) -> None:
    client.cookies.clear()
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _open_pos_shift(client) -> None:
    token = _csrf(client, "/pos/shift/start")
    r = client.post(
        "/pos/shift/start",
        data={
            "opening_cash": "0",
            "no_opening_float": "1",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text[:300]


def _submit_shop_pickup_order() -> int:
    from modules.catalog.models import Product, ProductKind
    from modules.messaging.chat_order_service import (
        add_product_to_cart,
        load_order_data,
        save_order_data,
        submit_cash_order,
    )
    from modules.messaging.web_chat_service import create_session
    from modules.settings.service import set_setting

    Session = get_session_factory()
    with Session() as db:
        set_setting(db, "shop_enabled", "1")
        product = Product(
            name_ar="بيتزا اختبار موقع",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("25.000"),
            show_in_shop=True,
            is_active=True,
        )
        db.add(product)
        db.flush()
        session, _msg = create_session(db)
        session.department = "shop"
        session.guest_name = "زبون الموقع"
        session.guest_phone = "0910001122"
        add_product_to_cart(db, session, product, Decimal("1"))
        data = load_order_data(session)
        data["fulfillment"] = "PICKUP"
        data["payment_kind"] = "CASH"
        save_order_data(session, data)
        sale = submit_cash_order(db, session)
        db.commit()
        return int(sale.id)


def test_website_pickup_order_stays_on_pos_live_refresh(client):
    sale_id = _submit_shop_pickup_order()
    _login(client)
    _open_pos_shift(client)

    page = client.get("/pos", follow_redirects=True)
    assert page.status_code == 200
    assert str(sale_id) in page.text
    assert f'data-web-chat-sale-ids="{sale_id}"' in page.text
    assert f'data-open-order="{sale_id}"' in page.text

    live = client.get("/pos/live", follow_redirects=False)
    assert live.status_code == 200
    assert str(sale_id) in live.text, "تحديث /pos/live أخفى طلب الموقع من جلسة البيع"
    assert f'data-web-chat-sale-ids="{sale_id}"' in live.text
    assert f'data-open-order="{sale_id}"' in live.text
    pickup_idx = live.text.find("pos-rail-section--pickup")
    assert pickup_idx != -1
    pickup_html = live.text[pickup_idx : pickup_idx + 700]
    assert "pos-rail-chat-badge" in pickup_html, "شارة عدد طلبات الاستلام اختفت بعد /pos/live"

    rails = client.get("/pos/web-chat-rails", follow_redirects=False)
    assert rails.status_code == 200
    assert f'data-web-chat-sale-ids="{sale_id}"' in rails.text


def test_website_pickup_order_appears_in_status_strip(client):
    sale_id = _submit_shop_pickup_order()
    _login(client)
    _open_pos_shift(client)

    page = client.get("/pos", follow_redirects=True)
    assert page.status_code == 200
    status_idx = page.text.find('id="pos-order-status-strip"')
    assert status_idx != -1
    status_html = page.text[status_idx : status_idx + 4000]
    assert str(sale_id) in status_html

    live = client.get("/pos/live", follow_redirects=False)
    assert live.status_code == 200
    live_idx = live.text.find('id="pos-order-status-strip"')
    assert live_idx != -1
    live_status = live.text[live_idx : live_idx + 4000]
    assert str(sale_id) in live_status


def test_web_chat_alert_js_repolls_rails_after_live_hub_swap():
    """تحديث /pos/live يستبدل الشريط؛ يجب إعادة جلب طلبات الموقع فوراً حتى لا تختفي."""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1] / "app" / "static" / "pos_web_chat_alert.js"
    ).read_text(encoding="utf-8")
    swap_idx = src.find("htmx:afterSwap")
    assert swap_idx != -1
    swap_src = src[swap_idx : swap_idx + 700]
    assert "pos-order-hub" in swap_src
    assert "pos-sidebar-live" in swap_src
    assert "pollChatRails" in swap_src
    assert "syncRailChatBadges" in src
    assert "pos-rail-chat-badge" in src
    html = (
        Path(__file__).resolve().parents[1] / "app" / "templates" / "pos.html"
    ).read_text(encoding="utf-8")
    assert "pos_web_chat_alert.js?v=5" in html
    assert "classList.add(\"is-open\")" not in src


def _submit_qr_table_dine_in_order() -> int:
    from modules.catalog.models import DiningTable, Product, ProductKind
    from modules.messaging.chat_order_service import (
        add_product_to_cart,
        load_order_data,
        save_order_data,
    )
    from modules.messaging.models import WebChatSession
    from modules.messaging.web_chat_service import create_session
    from modules.sales.models import Sale, SaleContext, SaleSource, SaleStatus
    from modules.sales.service import add_line_to_sale, create_draft_sale
    from modules.settings.service import set_setting

    Session = get_session_factory()
    with Session() as db:
        set_setting(db, "shop_enabled", "1")
        table = DiningTable(name_ar="طاولة QR اختبار", is_active=True)
        product = Product(
            name_ar="صنف طاولة QR",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("10.000"),
            show_in_shop=True,
            is_active=True,
        )
        db.add_all([table, product])
        db.flush()
        session, _msg = create_session(db)
        session.department = "shop"
        add_product_to_cart(db, session, product, Decimal("1"))
        sale = create_draft_sale(db, user_id=None, source=SaleSource.ONLINE)
        sale.context_type = SaleContext.TABLE
        sale.table_id = table.id
        sale.external_order_id = f"qrtable:{session.id}"
        sale.status = SaleStatus.DRAFT
        add_line_to_sale(db, sale.id, product.id, Decimal("1"), None)
        session.sale_id = sale.id
        session.order_phase = "submitted"
        data = load_order_data(session)
        data["fulfillment"] = "DINE_IN"
        save_order_data(session, data)
        db.commit()
        return int(sale.id)


def test_qr_table_order_does_not_land_in_pickup_rail(client):
    sale_id = _submit_qr_table_dine_in_order()
    _login(client)
    _open_pos_shift(client)

    rails = client.get("/pos/web-chat-rails", follow_redirects=False)
    assert rails.status_code == 200
    pickup_idx = rails.text.find("pos-chat-pickup-incoming")
    assert pickup_idx != -1
    pickup_html = rails.text[pickup_idx:]
    assert f'data-open-order="{sale_id}"' not in pickup_html
    assert f'data-web-chat-sale-ids="{sale_id}"' not in pickup_html

    live = client.get("/pos/live", follow_redirects=False)
    assert live.status_code == 200
    live_pickup = live.text.find("pos-chat-pickup-incoming")
    assert live_pickup != -1
    assert f'data-open-order="{sale_id}"' not in live.text[live_pickup : live_pickup + 1200]


def test_web_chat_rails_load_failure_does_not_return_empty_ok(client, monkeypatch):
    _login(client)
    _open_pos_shift(client)

    def _boom(*_a, **_k):
        raise RuntimeError("pending website orders unavailable")

    monkeypatch.setattr(
        "modules.messaging.chat_order_service.list_pending_chat_orders",
        _boom,
    )
    rails = client.get("/pos/web-chat-rails", follow_redirects=False)
    assert rails.status_code >= 500
    assert 'id="pos-chat-pickup-incoming"' not in rails.text

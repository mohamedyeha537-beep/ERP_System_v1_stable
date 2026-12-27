"""إدخال كمية بند السلة يدوياً في جلسة البيع، مع الإبقاء على +/−."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_pos_manual_qty_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.authz.service import get_cashier_role, hash_password  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.hr.models import Employee, EmployeeStatus  # noqa: E402
from modules.hr.pos_pin import hash_pos_pin  # noqa: E402
from modules.pos_shifts.models import PosShift, PosShiftStatus  # noqa: E402
from modules.sales.models import SaleContext, SaleSource  # noqa: E402
from modules.sales.router_web import _parse_pos_qty  # noqa: E402
from modules.sales.service import (  # noqa: E402
    SalesError,
    add_line_to_sale,
    create_draft_sale,
    load_sale_with_lines,
    set_line_quantity,
)

ROOT = Path(__file__).resolve().parents[1]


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
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


@pytest.fixture
def app_db():
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield client, session
            session.rollback()
    _fresh_db()


def _product(db, *, price: str = "10.000") -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=f"صنف-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _draft_line(db, *, qty: str = "1", price: str = "10.000"):
    sale = create_draft_sale(db, user_id=1, source=SaleSource.POS)
    sale.context_type = SaleContext.EXTERNAL
    db.flush()
    product = _product(db, price=price)
    add_line_to_sale(db, sale.id, product.id, Decimal(qty), user_id=1)
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    return sale, sale.lines[0]


def test_cart_template_exposes_manual_qty_input() -> None:
    cart = (ROOT / "app/templates/pos_cart_partial.html").read_text(encoding="utf-8")
    assert 'name="quantity"' in cart
    assert "pos-qty-input" in cart
    assert "/pos/set-line-qty/" in cart
    assert "pos-qty-btn" in cart
    assert 'value="1"' in cart
    assert 'value="-1"' in cart

    js = (ROOT / "app/templates/pos.html").read_text(encoding="utf-8")
    assert "/pos/set-line-qty/" in js
    assert "pos-qty-input" in js

    css = (ROOT / "app/static/pos.css").read_text(encoding="utf-8")
    assert ".pos-qty-input" in css


def test_set_line_quantity_updates_qty_and_total(db) -> None:
    sale, line = _draft_line(db, qty="1", price="10.000")
    set_line_quantity(db, sale.id, line.id, Decimal("7"))
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("7.0000")
    assert Decimal(str(sale.lines[0].line_total)) == Decimal("70.000")
    assert Decimal(str(sale.total)) == Decimal("70.000")


def test_set_line_quantity_same_value_is_noop(db) -> None:
    sale, line = _draft_line(db, qty="3", price="5.000")
    set_line_quantity(db, sale.id, line.id, Decimal("3"))
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("3.0000")
    assert Decimal(str(sale.total)) == Decimal("15.000")


def test_set_line_quantity_rejects_zero_and_invalid(db) -> None:
    sale, line = _draft_line(db)
    with pytest.raises(SalesError, match="أكبر من صفر"):
        set_line_quantity(db, sale.id, line.id, Decimal("0"))
    with pytest.raises(SalesError, match="أكبر من صفر"):
        set_line_quantity(db, sale.id, line.id, Decimal("-2"))
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("1.0000")


def test_parse_pos_qty_accepts_arabic_digits_and_rejects_scientific() -> None:
    assert _parse_pos_qty("٥") == Decimal("5")
    assert _parse_pos_qty("۷") == Decimal("7")
    assert _parse_pos_qty("2,5") == Decimal("2.5")
    with pytest.raises(SalesError, match="غير صالحة"):
        _parse_pos_qty("1e2")
    with pytest.raises(SalesError, match="غير صالحة"):
        _parse_pos_qty("1_000")
    with pytest.raises(SalesError, match="غير صالحة"):
        _parse_pos_qty("nan")


def test_set_line_quantity_cannot_go_below_kitchen_sent(db) -> None:
    sale, line = _draft_line(db, qty="3")
    line.kitchen_sent_qty = Decimal("2")
    db.flush()
    with pytest.raises(SalesError, match="مُرسل للمطبخ"):
        set_line_quantity(db, sale.id, line.id, Decimal("1"))
    set_line_quantity(db, sale.id, line.id, Decimal("2"))
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("2.0000")


def _csrf(client: TestClient, path: str) -> str:
    page = client.get(path, follow_redirects=True)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    if token:
        return token.group(1)
    meta = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
    assert meta, f"csrf missing on {path}"
    return meta.group(1)


def _login(client: TestClient, username: str, password: str) -> None:
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token
    login = client.post(
        "/auth/login",
        data={
            "username": username,
            "password": password,
            "csrf_token": token.group(1),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)


def _cashier_with_shift(db) -> tuple[User, PosShift]:
    role = get_cashier_role(db)
    assert role is not None
    user = User(
        username=f"cash-{uuid.uuid4().hex[:6]}",
        password_hash=hash_password("cash1234"),
        is_active=True,
        view_scope="restaurant",
    )
    user.roles = [role]
    db.add(user)
    db.flush()
    emp = Employee(
        full_name_ar="كاشير كمية",
        status=EmployeeStatus.ACTIVE,
        is_pos_cashier=True,
        business_domain="restaurant",
        user_id=int(user.id),
        pos_pin_hash=hash_pos_pin("1111"),
    )
    db.add(emp)
    db.flush()
    shift = PosShift(
        user_id=int(user.id),
        employee_id=int(emp.id),
        status=PosShiftStatus.OPEN,
    )
    db.add(shift)
    db.flush()
    return user, shift


def test_pos_set_line_qty_endpoint_updates_cart(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.EXTERNAL
    db.flush()
    product = _product(db, price="20.000")
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=int(user.id))
    db.commit()
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    line_id = int(sale.lines[0].id)

    _login(client, user.username, "cash1234")
    token = _csrf(client, "/pos/pin")
    pin = client.post(
        "/pos/pin/verify",
        data={"pin": "1111", "csrf_token": token},
        follow_redirects=False,
    )
    assert pin.status_code in (302, 303)

    token = _csrf(client, "/pos")
    opened = client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert opened.status_code == 200
    assert "pos-qty-input" in opened.text
    assert f"/pos/set-line-qty/{line_id}" in opened.text

    token = _csrf(client, "/pos")
    resp = client.post(
        f"/pos/set-line-qty/{line_id}",
        data={"quantity": "5", "csrf_token": token},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert resp.status_code == 200
    assert "pos-qty-input" in resp.text
    db.expire_all()
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("5.0000")
    assert Decimal(str(sale.total)) == Decimal("100.000")


def test_pos_adjust_line_plus_minus_still_works(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.EXTERNAL
    db.flush()
    product = _product(db, price="20.000")
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=int(user.id))
    db.commit()
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    line_id = int(sale.lines[0].id)

    _login(client, user.username, "cash1234")
    token = _csrf(client, "/pos/pin")
    pin = client.post(
        "/pos/pin/verify",
        data={"pin": "1111", "csrf_token": token},
        follow_redirects=False,
    )
    assert pin.status_code in (302, 303)

    token = _csrf(client, "/pos")
    opened = client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert opened.status_code == 200

    token = _csrf(client, "/pos")
    resp = client.post(
        f"/pos/adjust-line/{line_id}",
        data={"delta": "1", "csrf_token": token},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert resp.status_code == 200
    db.expire_all()
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    assert sale.lines[0].quantity == Decimal("2.0000")

"""عدد الجالسين على الطاولة: يُطلب عند إضافة صنف ويمكن تعديله لاحقاً."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_pos_table_guest_count_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ["SYNC_ENABLED"] = "false"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.authz.service import get_cashier_role, hash_password  # noqa: E402
from modules.catalog.models import DiningTable, Product, ProductCategory, ProductKind  # noqa: E402
from modules.hr.models import Employee, EmployeeStatus  # noqa: E402
from modules.hr.pos_pin import hash_pos_pin  # noqa: E402
from modules.pos_shifts.models import PosShift, PosShiftStatus  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleSource  # noqa: E402
from modules.sales.service import (  # noqa: E402
    SalesError,
    add_line_to_sale,
    create_draft_sale,
    load_sale_with_lines,
    parse_guest_count,
    set_sale_guest_count,
    table_guest_count_required,
)


def _fresh_db() -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    get_settings.cache_clear()
    reset_engine()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        for _ in range(8):
            try:
                if os.path.exists(path):
                    os.remove(path)
                break
            except OSError:
                reset_engine()


@pytest.fixture
def db():
    global _DB_NAME
    _DB_NAME = f"./tests/test_pos_table_guest_count_{uuid.uuid4().hex[:8]}.db"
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
    global _DB_NAME
    _DB_NAME = f"./tests/test_pos_table_guest_count_{uuid.uuid4().hex[:8]}.db"
    _fresh_db()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield client, session
            session.rollback()
    _fresh_db()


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
        full_name_ar="كاشير جالسين",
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


def _table(db, name: str = "طاولة 7") -> DiningTable:
    table = DiningTable(name_ar=name, capacity=4, is_active=True)
    db.add(table)
    db.flush()
    return table


def _product(db) -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    product = Product(
        name_ar=f"صنف-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal("10.000"),
        is_active=True,
    )
    db.add(product)
    db.flush()
    return product


def _cashier_session(client: TestClient, db, username: str) -> None:
    _login(client, username, "cash1234")
    token = _csrf(client, "/pos/pin")
    pin = client.post(
        "/pos/pin/verify",
        data={"pin": "1111", "csrf_token": token},
        follow_redirects=False,
    )
    assert pin.status_code in (302, 303)
    opened = client.get("/pos", follow_redirects=True)
    assert opened.status_code == 200


def test_parse_guest_count_accepts_arabic_digits_and_rejects_invalid() -> None:
    assert parse_guest_count("4") == 4
    assert parse_guest_count("٥") == 5
    with pytest.raises(SalesError):
        parse_guest_count("0")
    with pytest.raises(SalesError):
        parse_guest_count("")
    with pytest.raises(SalesError):
        parse_guest_count("100")


def test_table_guest_count_required_only_for_assigned_table(db) -> None:
    table = _table(db)
    sale = create_draft_sale(db, user_id=1, source=SaleSource.POS)
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    assert table_guest_count_required(sale) is True
    set_sale_guest_count(db, sale, 3)
    assert sale.guest_count == 3
    assert table_guest_count_required(sale) is False

    room = create_draft_sale(db, user_id=1, source=SaleSource.POS)
    room.context_type = SaleContext.ROOM
    assert table_guest_count_required(room) is False

    external = create_draft_sale(db, user_id=1, source=SaleSource.POS)
    external.context_type = SaleContext.EXTERNAL
    assert table_guest_count_required(external) is False


def test_pos_shows_guest_count_modal_and_edit_control(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    db.commit()
    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    selected = client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table.id)},
        follow_redirects=True,
    )
    assert selected.status_code == 200
    assert 'id="pos-guest-count-modal"' in selected.text
    assert "عدد الجالسين" in selected.text
    assert 'data-need-guest-count="1"' in selected.text
    assert "/pos/set-guest-count" in selected.text


def test_add_line_on_table_blocked_until_guest_count_set(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    db.commit()
    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table.id)},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    blocked = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "direct_add": "1",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert blocked.status_code == 200
    assert "عدد الجالسين" in blocked.text
    db.expire_all()
    sale = db.query(Sale).filter(Sale.table_id == int(table.id)).one()
    loaded = load_sale_with_lines(db, sale.id)
    assert loaded is not None
    assert loaded.lines == []


def test_set_guest_count_then_add_line_and_edit_later(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    db.commit()
    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table.id)},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    saved = client.post(
        "/pos/set-guest-count",
        data={"csrf_token": token, "guest_count": "4"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    assert 'data-guest-count="4"' in saved.text
    assert 'data-need-guest-count="0"' in saved.text

    token = _csrf(client, "/pos")
    added = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "direct_add": "1",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert added.status_code == 200
    db.expire_all()
    sale = db.query(Sale).filter(Sale.table_id == int(table.id)).one()
    loaded = load_sale_with_lines(db, sale.id)
    assert loaded is not None
    assert len(loaded.lines) == 1
    assert loaded.guest_count == 4

    token = _csrf(client, "/pos")
    edited = client.post(
        "/pos/set-guest-count",
        data={"csrf_token": token, "guest_count": "6"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert edited.status_code == 200
    assert 'data-guest-count="6"' in edited.text
    db.expire_all()
    refreshed = db.get(Sale, sale.id)
    assert refreshed is not None
    assert refreshed.guest_count == 6


def test_reopen_table_keeps_guest_count_without_forcing_reentry(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    sale.guest_count = 2
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=int(user.id))
    db.commit()
    sale_id = int(sale.id)

    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    reopened = client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table.id)},
        follow_redirects=True,
    )
    assert reopened.status_code == 200
    assert 'data-guest-count="2"' in reopened.text
    assert 'data-need-guest-count="0"' in reopened.text
    assert "تعديل العدد" in reopened.text

    token = _csrf(client, "/pos")
    added = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "direct_add": "1",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert added.status_code == 200
    db.expire_all()
    loaded = load_sale_with_lines(db, sale_id)
    assert loaded is not None
    assert loaded.lines[0].quantity == Decimal("2.0000")
    assert loaded.guest_count == 2


def test_existing_table_order_without_count_blocks_next_add(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=int(user.id))
    db.commit()

    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    blocked = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "direct_add": "1",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert blocked.status_code == 200
    assert "عدد الجالسين" in blocked.text
    db.expire_all()
    loaded = load_sale_with_lines(db, sale.id)
    assert loaded is not None
    assert loaded.lines[0].quantity == Decimal("1.0000")


def test_external_order_add_line_does_not_require_guest_count(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    product = _product(db)
    db.commit()

    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    switched = client.post(
        "/pos/set-context",
        data={"csrf_token": token, "context_type": "EXTERNAL"},
        follow_redirects=True,
    )
    assert switched.status_code == 200
    token = _csrf(client, "/pos")
    added = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "direct_add": "1",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert added.status_code == 200
    db.expire_all()
    loaded = (
        db.query(Sale)
        .filter(Sale.created_by_id == int(user.id), Sale.context_type == SaleContext.EXTERNAL)
        .order_by(Sale.id.desc())
        .first()
    )
    assert loaded is not None
    loaded = load_sale_with_lines(db, loaded.id)
    assert loaded is not None
    assert len(loaded.lines) == 1


def test_note_edit_on_table_without_guest_count_still_saves(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=int(user.id))
    db.commit()
    loaded = load_sale_with_lines(db, sale.id)
    assert loaded is not None
    line_id = int(loaded.lines[0].id)

    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    edited = client.post(
        "/pos/add-line",
        data={
            "csrf_token": token,
            "product_id": str(product.id),
            "quantity": "1",
            "line_id": str(line_id),
            "extra_note": "بدون بصل",
        },
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert edited.status_code == 200
    db.expire_all()
    refreshed = load_sale_with_lines(db, sale.id)
    assert refreshed is not None
    assert refreshed.lines[0].line_note == "بدون بصل"
    assert refreshed.guest_count is None


def test_qty_increase_blocked_until_guest_count_decrease_allowed(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    product = _product(db)
    sale = create_draft_sale(
        db, user_id=int(user.id), pos_shift_id=int(shift.id), source=SaleSource.POS
    )
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    add_line_to_sale(db, sale.id, product.id, Decimal("2"), user_id=int(user.id))
    db.commit()
    loaded = load_sale_with_lines(db, sale.id)
    assert loaded is not None
    line_id = int(loaded.lines[0].id)

    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    increased = client.post(
        f"/pos/adjust-line/{line_id}",
        data={"csrf_token": token, "delta": "1"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert increased.status_code == 200
    assert "عدد الجالسين" in increased.text
    db.expire_all()
    after_plus = load_sale_with_lines(db, sale.id)
    assert after_plus is not None
    assert after_plus.lines[0].quantity == Decimal("2.0000")

    token = _csrf(client, "/pos")
    decreased = client.post(
        f"/pos/adjust-line/{line_id}",
        data={"csrf_token": token, "delta": "-1"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert decreased.status_code == 200
    db.expire_all()
    after_minus = load_sale_with_lines(db, sale.id)
    assert after_minus is not None
    assert after_minus.lines[0].quantity == Decimal("1.0000")


def test_set_table_change_clears_guest_count(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table_a = _table(db, "طاولة أ")
    table_b = _table(db, "طاولة ب")
    db.commit()
    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table_a.id)},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    client.post(
        "/pos/set-guest-count",
        data={"csrf_token": token, "guest_count": "3"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    db.expire_all()
    sale = db.query(Sale).filter(Sale.table_id == int(table_a.id)).one()
    assert sale.guest_count == 3

    token = _csrf(client, "/pos")
    moved = client.post(
        "/pos/set-table",
        data={"csrf_token": token, "table_id": str(table_b.id)},
        follow_redirects=True,
    )
    assert moved.status_code == 200
    db.expire_all()
    refreshed = db.get(Sale, sale.id)
    assert refreshed is not None
    assert refreshed.table_id == int(table_b.id)
    assert refreshed.guest_count is None


def test_set_guest_count_accepts_arabic_digits(app_db) -> None:
    client, db = app_db
    user, shift = _cashier_with_shift(db)
    table = _table(db)
    db.commit()
    _cashier_session(client, db, user.username)
    token = _csrf(client, "/pos")
    client.post(
        "/pos/select-table",
        data={"csrf_token": token, "table_id": str(table.id)},
        follow_redirects=True,
    )
    page = client.get("/pos", follow_redirects=True)
    guest_input = re.search(
        r'<input[^>]*id="pos-guest-count-input"[^>]*>',
        page.text,
    )
    assert guest_input, "guest count input missing"
    assert 'type="text"' in guest_input.group(0)
    assert 'inputmode="numeric"' in guest_input.group(0)
    token = _csrf(client, "/pos")
    saved = client.post(
        "/pos/set-guest-count",
        data={"csrf_token": token, "guest_count": "٥"},
        headers={"HX-Request": "true"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    assert 'data-guest-count="5"' in saved.text
    db.expire_all()
    sale = db.query(Sale).filter(Sale.table_id == int(table.id)).one()
    assert sale.guest_count == 5

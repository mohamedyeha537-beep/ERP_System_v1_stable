"""خصم فاتورة المطعم يظهر للكاشير ويُطبَّق برمز/كود التفويض."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_pos_discount_otp_{uuid.uuid4().hex[:8]}.db"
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
from modules.catalog.models import Product, ProductKind  # noqa: E402
from modules.hr.models import Employee, EmployeeStatus  # noqa: E402
from modules.hr.pos_pin import hash_pos_pin  # noqa: E402
from modules.pos_shifts.models import PosShift, PosShiftStatus  # noqa: E402
from modules.sales.models import Sale, SaleContext, SaleStatus  # noqa: E402
from modules.sales.order_policy import (  # noqa: E402
    KEY_INVOICE_MONEY_DISCOUNT_ENABLED,
    user_can_apply_invoice_money_discount,
    user_can_see_invoice_money_discount,
)
from modules.sales.service import add_line_to_sale, create_draft_sale  # noqa: E402
from modules.security.supervisor_otp import (  # noqa: E402
    PURPOSE_POS_DISCOUNT,
    otp_purpose_required,
)
from modules.settings.service import set_setting  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _fresh_db() -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    os.environ["SYNC_ENABLED"] = "false"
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
                continue


@pytest.fixture
def app_db():
    global _DB_NAME
    _DB_NAME = f"./tests/test_pos_discount_otp_{uuid.uuid4().hex[:8]}.db"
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
    assert meta, f"csrf missing on {path} (final={page.url})"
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


def _enable_discount(db) -> None:
    set_setting(db, KEY_INVOICE_MONEY_DISCOUNT_ENABLED, "1")
    db.commit()


def _supervisor(db) -> Employee:
    emp = Employee(
        full_name_ar="مشرف خصم",
        status=EmployeeStatus.ACTIVE,
        is_pos_supervisor=True,
        business_domain="restaurant",
        phone="0917122552",
        pos_pin_hash=hash_pos_pin("4321"),
    )
    db.add(emp)
    db.flush()
    return emp


def _cashier(db) -> tuple[User, Employee, PosShift]:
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
        full_name_ar="كاشير عادي",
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
    return user, emp, shift


def _product(db, price: str = "100.000") -> Product:
    p = Product(
        name_ar=f"وجبة-{uuid.uuid4().hex[:5]}",
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _draft_with_line(db, *, user_id: int, shift_id: int, price: str = "100.000"):
    sale = create_draft_sale(db, user_id=user_id, pos_shift_id=shift_id)
    sale.context_type = SaleContext.EXTERNAL
    db.flush()
    product = _product(db, price=price)
    add_line_to_sale(db, sale.id, product.id, Decimal("1"), user_id=user_id)
    db.flush()
    return sale


def _cashier_session(client: TestClient, db, username: str) -> None:
    _login(client, username, "cash1234")
    token = _csrf(client, "/pos/pin")
    pin = client.post(
        "/pos/pin/verify",
        data={"pin": "1111", "csrf_token": token},
        follow_redirects=False,
    )
    assert pin.status_code in (302, 303)


def _admin_pos_session(client: TestClient, db) -> tuple[User, PosShift]:
    admin = db.query(User).filter(User.username == "admin").one()
    shift = (
        db.query(PosShift)
        .filter(PosShift.user_id == int(admin.id), PosShift.status == PosShiftStatus.OPEN)
        .first()
    )
    if shift is None:
        shift = PosShift(user_id=int(admin.id), status=PosShiftStatus.OPEN)
        db.add(shift)
        db.flush()
    db.commit()
    _login(client, "admin", "admin123")
    return admin, shift


def _fake_otp_sender(captured: dict[str, str]):
    def _fake_send(_db, *, supervisors, code, domain, purpose, ref_label):
        captured["code"] = code
        captured["purpose"] = purpose
        captured["label"] = ref_label
        return 1

    return _fake_send


def test_sidebar_and_orders_templates_expose_cashier_otp_discount():
    sidebar = (ROOT / "app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    assert "show_invoice_discount" in sidebar or "can_apply_invoice_discount" in sidebar
    assert "discount_otp" in sidebar
    assert "/pos/discount-otp/request" in sidebar

    hub = (ROOT / "app/templates/pos_all_orders_panel.html").read_text(encoding="utf-8")
    assert "تطبيق خصم" in hub
    assert "pos-discount-open" in hub or "discount_sale" in hub
    assert "/sales/invoices/" not in hub.split("تطبيق خصم")[0][-180:] or "pos-discount" in hub


def test_discount_otp_purpose_is_required_for_restaurant(app_db):
    _client, db = app_db
    assert PURPOSE_POS_DISCOUNT == "pos_discount"
    assert otp_purpose_required(db, PURPOSE_POS_DISCOUNT) is True


def test_regular_cashier_can_see_and_apply_discount_when_enabled(app_db, monkeypatch):
    _client, db = app_db
    _enable_discount(db)
    cashier, _emp, _shift = _cashier(db)
    db.commit()
    monkeypatch.setattr(
        "modules.platform.business_domain.is_system_admin",
        lambda _u: False,
    )
    assert user_can_see_invoice_money_discount(cashier, db) is True
    assert user_can_apply_invoice_money_discount(cashier, db) is True


def test_cashier_pos_shows_discount_form_with_auth_code_on_open_invoice(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    cashier, _emp, shift = _cashier(db)
    sale = _draft_with_line(db, user_id=int(cashier.id), shift_id=int(shift.id))
    db.commit()
    _cashier_session(client, db, cashier.username)
    token = _csrf(client, "/pos")
    opened = client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert opened.status_code == 200
    assert "تطبيق خصم مشرف" in opened.text
    assert 'id="pos-open-discount"' in opened.text
    assert 'id="pos-discount-modal"' in opened.text
    assert "إرسال رمز للمشرف" in opened.text
    assert 'name="discount_otp"' in opened.text
    assert 'name="supervisor_pin"' in opened.text
    assert 'data-otp-url="/pos/discount-otp/request"' in opened.text
    assert "openDiscount.open" in opened.text
    assert "pos-discount-draft" in opened.text


def test_admin_pos_shows_discount_form_with_auth_code_on_open_invoice(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    token = _csrf(client, "/pos")
    opened = client.post(
        f"/pos/open-order/{sale.id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert opened.status_code == 200
    assert "تطبيق خصم مشرف" in opened.text
    assert "إرسال رمز للمشرف" in opened.text
    assert 'name="discount_otp"' in opened.text
    assert 'name="supervisor_pin"' in opened.text
    assert "openDiscount.open" in opened.text
    assert "pos-discount-draft" in opened.text


def test_cashier_cannot_apply_open_discount_without_auth_code(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    cashier, _emp, shift = _cashier(db)
    sale = _draft_with_line(db, user_id=int(cashier.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    _cashier_session(client, db, cashier.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    resp = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض",
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("100.000")


def test_cashier_applies_open_discount_with_supervisor_pin(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    cashier, _emp, shift = _cashier(db)
    sale = _draft_with_line(db, user_id=int(cashier.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    _cashier_session(client, db, cashier.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض مشرف",
            "supervisor_pin": "4321",
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303), applied.headers.get("location")
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000"), applied.headers.get(
        "location"
    )


def test_cashier_applies_open_discount_with_supervisor_otp(app_db, monkeypatch):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    cashier, _emp, shift = _cashier(db)
    sale = _draft_with_line(db, user_id=int(cashier.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    _cashier_session(client, db, cashier.username)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    sent = client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
        },
        follow_redirects=False,
    )
    assert sent.status_code == 200
    assert sent.json().get("ok") is True
    assert captured.get("purpose") == PURPOSE_POS_DISCOUNT
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض مشرف",
            "discount_otp": captured["code"],
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000")


def test_cashier_orders_hub_shows_completed_invoice_discount_button(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    cashier, _emp, shift = _cashier(db)
    sale = _draft_with_line(db, user_id=int(cashier.id), shift_id=int(shift.id))
    sale.status = SaleStatus.COMPLETED
    db.commit()
    sale_id = int(sale.id)
    _cashier_session(client, db, cashier.username)
    hub = client.get("/pos/orders-hub", follow_redirects=True)
    assert hub.status_code == 200
    assert "تطبيق خصم" in hub.text
    assert f'data-sale-id="{sale_id}"' in hub.text
    assert "pos-discount-open" in hub.text


def test_admin_cannot_apply_open_discount_without_auth_code(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    resp = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض",
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("100.000")


def test_admin_applies_open_discount_in_cashier_session_with_supervisor_otp(
    app_db, monkeypatch
):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    sent = client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
        },
        follow_redirects=False,
    )
    assert sent.status_code == 200
    assert sent.json().get("ok") is True
    assert captured.get("purpose") == PURPOSE_POS_DISCOUNT
    assert "17" in (captured.get("label") or "")
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض مشرف",
            "discount_otp": captured["code"],
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000")


def test_admin_applies_open_discount_with_supervisor_pin(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    assert "sqlite" in get_settings().database_url
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_reason": "تخفيض مشرف",
            "supervisor_pin": "4321",
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303), applied.headers.get("location")
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000"), applied.headers.get(
        "location"
    )


def test_wrong_pin_does_not_block_valid_otp(app_db, monkeypatch):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    sent = client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
        },
    )
    assert sent.status_code == 200
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
            "discount_otp": captured["code"],
            "supervisor_pin": "0000",
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000")


def test_failed_apply_does_not_consume_discount_otp(app_db, monkeypatch):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
        },
    )

    def _boom(*_a, **_k):
        from modules.sales.invoice_edit import InvoiceEditError

        raise InvoiceEditError("تعذّر تطبيق الخصم مؤقتاً.")

    monkeypatch.setattr(
        "modules.sales.invoice_edit.apply_open_sale_money_discount",
        _boom,
    )
    token = _csrf(client, "/pos")
    failed = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
            "discount_otp": captured["code"],
        },
        follow_redirects=False,
    )
    assert failed.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("100.000")

    monkeypatch.undo()
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    applied = client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
            "discount_otp": captured["code"],
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000")


def test_otp_for_one_amount_cannot_apply_another_amount(app_db, monkeypatch):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    client.post(
        f"/pos/open-order/{sale_id}",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    token = _csrf(client, "/pos")
    client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "5",
        },
    )
    token = _csrf(client, "/pos")
    client.post(
        "/pos/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "20",
            "discount_otp": captured["code"],
        },
        follow_redirects=False,
    )
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("100.000")


def test_admin_can_discount_completed_invoice_from_pos_with_otp(app_db, monkeypatch):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin, shift = _admin_pos_session(client, db)
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    sale.status = SaleStatus.COMPLETED
    db.commit()
    sale_id = int(sale.id)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "modules.security.supervisor_otp._send_otp_whatsapp",
        _fake_otp_sender(captured),
    )
    token = _csrf(client, "/pos")
    sent = client.post(
        "/pos/discount-otp/request",
        data={
            "csrf_token": token,
            "sale_id": str(sale_id),
            "discount_amount": "17",
        },
    )
    assert sent.status_code == 200
    assert sent.json().get("ok") is True
    token = _csrf(client, "/pos")
    applied = client.post(
        f"/pos/invoices/{sale_id}/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
            "discount_otp": captured["code"],
            "discount_reason": "خصم بعد الإغلاق",
        },
        follow_redirects=False,
    )
    assert applied.status_code in (302, 303)
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("83.000")


def test_admin_invoice_discount_also_requires_otp(app_db):
    client, db = app_db
    _enable_discount(db)
    _supervisor(db)
    admin = db.query(User).filter(User.username == "admin").one()
    shift = PosShift(user_id=int(admin.id), status=PosShiftStatus.OPEN)
    db.add(shift)
    db.flush()
    sale = _draft_with_line(db, user_id=int(admin.id), shift_id=int(shift.id))
    sale.status = SaleStatus.COMPLETED
    db.commit()
    sale_id = int(sale.id)
    _login(client, "admin", "admin123")
    token = _csrf(client, f"/sales/invoices/{sale_id}/edit")
    client.post(
        f"/sales/invoices/{sale_id}/apply-discount",
        data={
            "csrf_token": token,
            "discount_amount": "17",
        },
        follow_redirects=False,
    )
    db.expire_all()
    refreshed = db.get(Sale, sale_id)
    assert refreshed is not None
    assert Decimal(str(refreshed.total)) == Decimal("100.000")

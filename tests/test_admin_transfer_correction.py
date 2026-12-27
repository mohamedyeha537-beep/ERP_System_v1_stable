"""تصحيح الأدمن لتحويل خزينة نُفّذ من الحساب الخطأ."""
from __future__ import annotations

import os
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_admin_transfer_correction_{uuid.uuid4().hex[:8]}.db"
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
from modules.authz.models import Role, User  # noqa: E402
from modules.authz.permissions import TREASURY_CLERK_ROLE_NAME_AR  # noqa: E402
from modules.authz.service import hash_password  # noqa: E402
from modules.gl.purchase_custody_wallets import ensure_purchase_custody_wallets  # noqa: E402
from modules.payments.models import (  # noqa: E402
    PaymentTransfer,
    PaymentTransferType,
    RESTAURANT_PURCHASE_CUSTODY_BANK_PM_NAME,
)
from modules.payments.service import (  # noqa: E402
    TRANSFER_STATUS_POSTED,
    TRANSFER_STATUS_VOIDED,
    method_current_balance,
    record_manual_transfer,
    record_owner_capital,
)
from modules.payments.shift_handoff_service import (  # noqa: E402
    ensure_main_treasury_payment_methods,
)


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
    get_settings.cache_clear()
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _csrf(html: str) -> str:
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if token is None:
        token = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert token
    return token.group(1)


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> None:
    client.cookies.clear()
    page = client.get("/auth/login")
    login = client.post(
        "/auth/login",
        data={
            "username": username,
            "password": password,
            "csrf_token": _csrf(page.text),
        },
        follow_redirects=False,
    )
    assert login.status_code in (302, 303)


def _admin(db) -> User:
    return db.query(User).filter(User.username == "admin").one()


def _seed_wrong_cash_custody_transfer(db):
    uid = int(_admin(db).id)
    mains = ensure_main_treasury_payment_methods(db)
    cash = mains["CASH"]
    bank = mains["BANK"]
    ensure_purchase_custody_wallets(db)
    from modules.payments.models import PaymentMethod

    custody_bank = (
        db.query(PaymentMethod)
        .filter(PaymentMethod.name_ar == RESTAURANT_PURCHASE_CUSTODY_BANK_PM_NAME)
        .one()
    )
    record_owner_capital(
        db,
        to_payment_method_id=int(cash.id),
        amount=Decimal("5000"),
        user_id=uid,
        note="seed cash",
    )
    record_owner_capital(
        db,
        to_payment_method_id=int(bank.id),
        amount=Decimal("5000"),
        user_id=uid,
        note="seed bank",
        bank_ref="seed-bank",
    )
    tf = record_manual_transfer(
        db,
        from_payment_method_id=int(cash.id),
        to_payment_method_id=int(custody_bank.id),
        amount=Decimal("3377.250"),
        user_id=uid,
        note="عهدة مشتريات بالخطأ من الكاش",
        bank_ref="001083096",
    )
    db.flush()
    return {
        "cash": cash,
        "bank": bank,
        "custody_bank": custody_bank,
        "transfer": tf,
        "uid": uid,
    }


def test_admin_reverse_restores_wrong_cash_transfer_balances(client):
    from modules.payments.transfer_correction import reverse_posted_manual_transfer

    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        cash_id = int(seeded["cash"].id)
        custody_id = int(seeded["custody_bank"].id)
        tf_id = int(seeded["transfer"].id)
        assert method_current_balance(db, cash_id) == Decimal("1622.750")
        assert method_current_balance(db, custody_id) == Decimal("3377.250")

        reverse_posted_manual_transfer(
            db,
            transfer_id=tf_id,
            user_id=int(seeded["uid"]),
            reason="نُفّذ من خزينة الكاش بدل المصرف",
        )
        db.flush()
        tf = db.get(PaymentTransfer, tf_id)
        assert tf is not None
        assert (tf.status or "").upper() == TRANSFER_STATUS_VOIDED
        assert method_current_balance(db, cash_id) == Decimal("5000.000")
        assert method_current_balance(db, custody_id) == Decimal("0.000")
        db.commit()


def test_admin_can_repost_correct_bank_transfer_after_reverse(client):
    from modules.payments.transfer_correction import (
        execute_corrected_manual_transfer,
        reverse_posted_manual_transfer,
    )

    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        reverse_posted_manual_transfer(
            db,
            transfer_id=int(seeded["transfer"].id),
            user_id=int(seeded["uid"]),
            reason="تصحيح المصدر",
        )
        corrected = execute_corrected_manual_transfer(
            db,
            replaces_transfer_id=int(seeded["transfer"].id),
            from_payment_method_id=int(seeded["bank"].id),
            to_payment_method_id=int(seeded["custody_bank"].id),
            amount=Decimal("3377.250"),
            user_id=int(seeded["uid"]),
            note="تصحيح: تمويل العهدة من خزينة المصرف",
            bank_ref="001083096",
        )
        db.flush()
        assert corrected.replaces_transfer_id == int(seeded["transfer"].id)
        assert (corrected.status or TRANSFER_STATUS_POSTED).upper() == TRANSFER_STATUS_POSTED
        assert method_current_balance(db, int(seeded["cash"].id)) == Decimal("5000.000")
        assert method_current_balance(db, int(seeded["bank"].id)) == Decimal("1622.750")
        assert method_current_balance(db, int(seeded["custody_bank"].id)) == Decimal(
            "3377.250"
        )
        db.commit()


def test_shift_handoff_cannot_be_reversed_from_admin_correction(client):
    from modules.payments.transfer_correction import (
        TransferCorrectionError,
        reverse_posted_manual_transfer,
    )

    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        handoff = PaymentTransfer(
            transfer_type=PaymentTransferType.SHIFT_HANDOFF,
            from_payment_method_id=int(seeded["cash"].id),
            to_payment_method_id=int(seeded["bank"].id),
            amount=Decimal("10.000"),
            note="اعتماد جلسة",
            status=TRANSFER_STATUS_POSTED,
            created_by_id=int(seeded["uid"]),
        )
        db.add(handoff)
        db.flush()
        with pytest.raises(TransferCorrectionError):
            reverse_posted_manual_transfer(
                db,
                transfer_id=int(handoff.id),
                user_id=int(seeded["uid"]),
                reason="لا يجوز",
            )


def test_transfer_detail_shows_admin_reverse_and_correct_actions(client):
    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        tf_id = int(seeded["transfer"].id)
        db.commit()

    _login(client)
    page = client.get(f"/reports/transactions/transfer/{tf_id}")
    assert page.status_code == 200
    assert "عكس العملية" in page.text
    assert "تصحيح العملية" in page.text
    assert f"/reports/transactions/transfer/{tf_id}/reverse" in page.text
    assert f"/reports/transactions/transfer/{tf_id}/correct" in page.text


def test_admin_correct_flow_reverses_then_posts_from_bank(client):
    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        tf_id = int(seeded["transfer"].id)
        cash_id = int(seeded["cash"].id)
        bank_id = int(seeded["bank"].id)
        custody_id = int(seeded["custody_bank"].id)
        db.commit()

    _login(client)
    detail = client.get(f"/reports/transactions/transfer/{tf_id}")
    reverse = client.post(
        f"/reports/transactions/transfer/{tf_id}/reverse",
        data={
            "csrf_token": _csrf(detail.text),
            "reason": "نُفّذ من خزينة الكاش بدل المصرف",
        },
        follow_redirects=False,
    )
    assert reverse.status_code in (302, 303)

    form = client.get(f"/reports/transactions/transfer/{tf_id}/correct")
    assert form.status_code == 200
    assert "تنفيذ العملية الصحيحة" in form.text

    posted = client.post(
        f"/reports/transactions/transfer/{tf_id}/correct",
        data={
            "csrf_token": _csrf(form.text),
            "from_payment_method_id": str(bank_id),
            "to_payment_method_id": str(custody_id),
            "amount": "3377.250",
            "bank_ref": "001083096",
            "note": "تصحيح تمويل العهدة من خزينة المصرف",
        },
        follow_redirects=False,
    )
    assert posted.status_code in (302, 303)

    Session = get_session_factory()
    with Session() as db:
        original = db.get(PaymentTransfer, tf_id)
        assert original is not None
        assert (original.status or "").upper() == TRANSFER_STATUS_VOIDED
        replacement = (
            db.query(PaymentTransfer)
            .filter(PaymentTransfer.replaces_transfer_id == tf_id)
            .one()
        )
        assert int(replacement.from_payment_method_id) == bank_id
        assert method_current_balance(db, cash_id) == Decimal("5000.000")
        assert method_current_balance(db, bank_id) == Decimal("1622.750")
        assert method_current_balance(db, custody_id) == Decimal("3377.250")


def test_reverse_refused_when_destination_already_spent(client):
    from modules.payments.transfer_correction import (
        TransferCorrectionError,
        reverse_posted_manual_transfer,
    )

    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        record_manual_transfer(
            db,
            from_payment_method_id=int(seeded["custody_bank"].id),
            to_payment_method_id=int(seeded["bank"].id),
            amount=Decimal("3377.250"),
            user_id=int(seeded["uid"]),
            note="صرف العهدة قبل التصحيح",
            bank_ref="spent-1",
        )
        db.flush()
        with pytest.raises(TransferCorrectionError):
            reverse_posted_manual_transfer(
                db,
                transfer_id=int(seeded["transfer"].id),
                user_id=int(seeded["uid"]),
                reason="الرصيد غير كاف",
            )


def test_correct_blocked_when_custody_draft_replacement_exists(client):
    from modules.payments.transfer_correction import (
        TransferCorrectionError,
        execute_corrected_manual_transfer,
        reverse_posted_manual_transfer,
    )
    from modules.payments.treasury_desk import reopen_custody_transfer_to_draft

    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        draft = reopen_custody_transfer_to_draft(
            db,
            transfer_id=int(seeded["transfer"].id),
            admin_user_id=int(seeded["uid"]),
        )
        db.flush()
        with pytest.raises(TransferCorrectionError):
            reverse_posted_manual_transfer(
                db,
                transfer_id=int(seeded["transfer"].id),
                user_id=int(seeded["uid"]),
                reason="مسودة قائمة",
            )
        with pytest.raises(TransferCorrectionError):
            execute_corrected_manual_transfer(
                db,
                replaces_transfer_id=int(seeded["transfer"].id),
                from_payment_method_id=int(seeded["bank"].id),
                to_payment_method_id=int(seeded["custody_bank"].id),
                amount=Decimal("3377.250"),
                user_id=int(seeded["uid"]),
                note="محاولة تصحيح مزدوج",
                bank_ref="001083096",
            )
        assert draft.id is not None


def test_treasury_clerk_cannot_reverse_transfer(client):
    Session = get_session_factory()
    with Session() as db:
        seeded = _seed_wrong_cash_custody_transfer(db)
        tf_id = int(seeded["transfer"].id)
        role = db.query(Role).filter(Role.name_ar == TREASURY_CLERK_ROLE_NAME_AR).one()
        clerk = User(
            username="clerk_fix",
            password_hash=hash_password("clerk123"),
            is_active=True,
        )
        clerk.roles.append(role)
        db.add(clerk)
        db.commit()

    _login(client, "clerk_fix", "clerk123")
    page = client.get(f"/reports/transactions/transfer/{tf_id}", follow_redirects=False)
    if page.status_code == 200:
        assert "عكس العملية" not in page.text
        token_match = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
        token = token_match.group(1) if token_match else "x"
    else:
        token = "x"
    denied = client.post(
        f"/reports/transactions/transfer/{tf_id}/reverse",
        data={"csrf_token": token, "reason": "محاولة غير مصرح"},
        follow_redirects=False,
    )
    assert denied.status_code in (302, 303, 401, 403)
    Session = get_session_factory()
    with Session() as db:
        tf = db.get(PaymentTransfer, tf_id)
        assert tf is not None
        assert (tf.status or TRANSFER_STATUS_POSTED).upper() == TRANSFER_STATUS_POSTED

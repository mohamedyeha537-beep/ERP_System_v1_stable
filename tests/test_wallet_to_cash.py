"""تحويل محفظة → استقبال/خزينة — صلاحية + أثر الأرصدة."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_wallet_to_cash_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import Permission, Role, User  # noqa: E402
from modules.authz.permissions import (  # noqa: E402
    CUSTOMERS_WALLET_TO_CASH,
    TREASURY_CLERK_ROLE_NAME_AR,
)
from modules.authz.service import user_has_permission  # noqa: E402
from modules.customers.models import Customer, CustomerBusinessDomain, CustomerType  # noqa: E402
from modules.customers.service import adjust_wallet  # noqa: E402
from modules.customers.wallet_to_cash import (  # noqa: E402
    DEST_MAIN_TREASURY,
    DEST_RECEPTION,
    transfer_wallet_to_cash_account,
)
from modules.payments.service import (  # noqa: E402
    ensure_hotel_reception_payment_methods,
    method_current_balance,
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
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def _admin(db) -> User:
    return db.query(User).filter(User.username == "admin").one()


def _make_customer(db, *, company: bool = False, wallet: str = "100.000") -> Customer:
    c = Customer(
        name="شركة اختبار" if company else "عميل اختبار",
        company_name="شركة اختبار" if company else None,
        customer_type=CustomerType.COMPANY if company else CustomerType.INDIVIDUAL,
        phone=f"091{uuid.uuid4().hex[:7]}",
        is_active=True,
        business_domain=CustomerBusinessDomain.HOTEL,
        wallet_balance=Decimal("0"),
    )
    db.add(c)
    db.flush()
    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=Decimal(wallet),
        note="شحن اختبار",
        user_id=int(_admin(db).id),
    )
    db.refresh(c)
    return c


def test_admin_has_wallet_to_cash_permission(db):
    admin = _admin(db)
    assert user_has_permission(admin, CUSTOMERS_WALLET_TO_CASH)
    perm = db.scalar(
        select(Permission).where(Permission.code == CUSTOMERS_WALLET_TO_CASH)
    )
    assert perm is not None


def test_treasury_role_does_not_include_wallet_to_cash_by_default(db):
    role = db.query(Role).filter(Role.name_ar == TREASURY_CLERK_ROLE_NAME_AR).one_or_none()
    assert role is not None
    codes = {p.code for p in role.permissions}
    assert CUSTOMERS_WALLET_TO_CASH not in codes


def test_transfer_wallet_to_reception_increases_cash(db):
    c = _make_customer(db, wallet="50.000")
    recv = ensure_hotel_reception_payment_methods(db)
    before = method_current_balance(db, int(recv["CASH"].id))
    admin = _admin(db)

    transfer_wallet_to_cash_account(
        db,
        customer_id=int(c.id),
        amount=Decimal("30.000"),
        destination=DEST_RECEPTION,
        method_kind="CASH",
        user_id=int(admin.id),
        note="تصحيح اختبار",
    )
    db.refresh(c)
    after = method_current_balance(db, int(recv["CASH"].id))

    assert Decimal(str(c.wallet_balance)) == Decimal("20.000")
    assert after == before + Decimal("30.000")


def test_transfer_wallet_to_main_treasury_company(db):
    c = _make_customer(db, company=True, wallet="80.000")
    mains = ensure_main_treasury_payment_methods(db)
    before = method_current_balance(db, int(mains["CASH"].id))
    admin = _admin(db)

    transfer_wallet_to_cash_account(
        db,
        customer_id=int(c.id),
        amount=Decimal("80.000"),
        destination=DEST_MAIN_TREASURY,
        method_kind="CASH",
        user_id=int(admin.id),
        note="إقفال",
    )
    db.refresh(c)
    after = method_current_balance(db, int(mains["CASH"].id))

    assert Decimal(str(c.wallet_balance)) == Decimal("0.000")
    assert after == before + Decimal("80.000")


def test_cannot_transfer_more_than_wallet(db):
    from modules.customers.service import CustomersError

    c = _make_customer(db, wallet="10.000")
    with pytest.raises(CustomersError):
        transfer_wallet_to_cash_account(
            db,
            customer_id=int(c.id),
            amount=Decimal("11.000"),
            destination=DEST_RECEPTION,
            user_id=int(_admin(db).id),
        )


def test_grant_to_treasury_user_enables_permission(db):
    role = db.query(Role).filter(Role.name_ar == TREASURY_CLERK_ROLE_NAME_AR).one()
    clerk = User(
        username=f"treas_{uuid.uuid4().hex[:6]}",
        password_hash="x",
        is_active=True,
    )
    clerk.roles = [role]
    db.add(clerk)
    db.flush()
    assert not user_has_permission(clerk, CUSTOMERS_WALLET_TO_CASH)

    perm = db.scalar(
        select(Permission).where(Permission.code == CUSTOMERS_WALLET_TO_CASH)
    )
    assert perm is not None
    clerk.permission_grants = [perm]
    db.flush()
    db.refresh(clerk)
    assert user_has_permission(clerk, CUSTOMERS_WALLET_TO_CASH)

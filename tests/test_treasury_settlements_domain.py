"""تصفية سدادات الموردين حسب مجال المطعم/الفندق."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

_DB_NAME = f"./tests/test_treasury_settlements_domain_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.payments.models import (  # noqa: E402
    PaymentMethod,
    PaymentMethodDomain,
    PaymentMethodKind,
    Purchase,
    PurchaseKind,
    PurchasePayment,
)
from modules.payments.treasury_desk import list_recent_supplier_settlements  # noqa: E402
from modules.platform.business_domain import BusinessDomain  # noqa: E402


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


def _pm(db, name: str, domain: PaymentMethodDomain) -> PaymentMethod:
    row = PaymentMethod(
        name_ar=name,
        kind=PaymentMethodKind.CASH,
        is_active=True,
        can_pay=True,
        sort_order=10,
        business_domain=domain,
    )
    db.add(row)
    db.flush()
    return row


def test_recent_settlements_restaurant_hides_hotel_reception(db):
    rest = _pm(db, f"خزينة-مطعم-{uuid.uuid4().hex[:6]}", PaymentMethodDomain.RESTAURANT)
    hotel = _pm(db, f"استقبال-فندق-{uuid.uuid4().hex[:6]}", PaymentMethodDomain.HOTEL)
    now = datetime.now(timezone.utc)
    p_rest = Purchase(
        kind=PurchaseKind.INVENTORY,
        payment_method_id=rest.id,
        amount=Decimal("50.000"),
        supplier="مورد مطعم",
        business_domain=PaymentMethodDomain.RESTAURANT,
        created_at=now,
    )
    p_hotel = Purchase(
        kind=PurchaseKind.INVENTORY,
        payment_method_id=hotel.id,
        amount=Decimal("80.000"),
        supplier="مورد فندق",
        business_domain=PaymentMethodDomain.HOTEL,
        created_at=now,
    )
    db.add_all([p_rest, p_hotel])
    db.flush()
    pay_rest = PurchasePayment(
        purchase_id=p_rest.id,
        payment_method_id=rest.id,
        amount=Decimal("50.000"),
        created_at=now,
    )
    pay_hotel = PurchasePayment(
        purchase_id=p_hotel.id,
        payment_method_id=hotel.id,
        amount=Decimal("80.000"),
        created_at=now,
    )
    db.add_all([pay_rest, pay_hotel])
    db.flush()

    since = now - timedelta(days=1)
    all_rows = list_recent_supplier_settlements(db, since=since, limit=20, domain=None)
    assert {int(r.id) for r in all_rows} >= {int(pay_rest.id), int(pay_hotel.id)}

    rest_rows = list_recent_supplier_settlements(
        db, since=since, limit=20, domain=BusinessDomain.RESTAURANT
    )
    ids = {int(r.id) for r in rest_rows}
    assert int(pay_rest.id) in ids
    assert int(pay_hotel.id) not in ids

    hotel_rows = list_recent_supplier_settlements(
        db, since=since, limit=20, domain=BusinessDomain.HOTEL
    )
    ids_h = {int(r.id) for r in hotel_rows}
    assert int(pay_hotel.id) in ids_h
    assert int(pay_rest.id) not in ids_h

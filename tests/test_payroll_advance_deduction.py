"""سلفة الموظف تُخصم من الراتب عند الدفع وتُسجَّل مسدّدة."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB = f"./tests/test_payroll_adv_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ.setdefault("RUN_BACKGROUND_JOBS", "false")
os.environ.setdefault("SYNC_ENABLED", "false")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hr.models import (  # noqa: E402
    AdvanceStatus,
    Employee,
    EmployeeStatus,
    PayType,
    SalaryAdvance,
)
from modules.hr.service import (  # noqa: E402
    create_payroll_run,
    grant_advance,
    outstanding_advances_for,
    pay_run,
    upsert_employee,
)
from modules.payments.service import record_owner_capital  # noqa: E402
from modules.payments.shift_handoff_service import (  # noqa: E402
    ensure_main_treasury_payment_methods,
)


def _fresh() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        p = _DB + extra
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


@pytest.fixture
def db():
    _fresh()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh()


def test_advance_is_withheld_and_settled_on_payroll_pay(db):
    uid = db.scalar(select(User.id).where(User.username == "admin"))
    emp = upsert_employee(
        db,
        emp_id=None,
        full_name_ar=f"موظف-سلف-{uuid.uuid4().hex[:6]}",
        job_title="كاشير",
        national_id=None,
        phone=None,
        pay_type=PayType.MONTHLY,
        base_monthly_salary=Decimal("3500.000"),
        hourly_rate=Decimal("0"),
        standard_hours_per_day=Decimal("8"),
        overtime_multiplier=Decimal("1.50"),
        status=EmployeeStatus.ACTIVE,
        hired_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        business_domain="restaurant",
    )
    treas = ensure_main_treasury_payment_methods(db)
    wallet = treas["CASH"]
    record_owner_capital(
        db,
        to_payment_method_id=int(wallet.id),
        amount=Decimal("20000.000"),
        user_id=uid,
        note="اختبار",
    )
    grant_advance(
        db,
        employee_id=int(emp.id),
        amount=Decimal("200.000"),
        payment_method_id=int(wallet.id),
        record_as_expense=True,
        notes="سلفة اختبار راتب",
        given_by_id=uid,
    )
    assert outstanding_advances_for(db, int(emp.id)) == Decimal("200.000")

    now = datetime.now(timezone.utc)
    run = create_payroll_run(
        db,
        year=now.year,
        month=now.month,
        user_id=uid,
        business_domain="restaurant",
    )
    entry = next(e for e in run.entries if e.employee_id == emp.id)
    assert Decimal(str(entry.advances)) == Decimal("200.000")
    assert Decimal(str(entry.net_pay)) == Decimal("3300.000")

    pay_run(db, run_id=run.id, payment_method_id=int(wallet.id), user_id=uid)
    db.flush()

    assert outstanding_advances_for(db, int(emp.id)) == Decimal("0.000")
    adv = db.scalar(
        select(SalaryAdvance).where(SalaryAdvance.employee_id == emp.id)
    )
    assert adv is not None
    assert adv.status == AdvanceStatus.FULLY_REPAID
    assert Decimal(str(adv.repaid_amount)) == Decimal("200.000")

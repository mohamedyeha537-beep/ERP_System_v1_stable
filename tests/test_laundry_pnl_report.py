"""تقرير أرباح ومصروفات قسم المغسلة."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_laundry_pnl_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    BookingPaymentStatus,
    BookingStatus,
    GuestType,
    HotelBooking,
    HotelBookingService,
    HotelRoomType,
    RecordKind,
)
from modules.hotel.laundry_pnl import (  # noqa: E402
    build_laundry_pnl_report,
    ensure_laundry_hr_department,
    is_laundry_expense_category,
)
from modules.hotel.models import HotelRoom  # noqa: E402
from modules.hr.models import (  # noqa: E402
    Employee,
    EmployeeStatus,
    PayrollEntry,
    PayrollRun,
    PayrollStatus,
)
from modules.payments.models import PaymentMethod, PaymentMethodKind, Purchase, PurchaseKind  # noqa: E402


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


def test_is_laundry_expense_category():
    assert is_laundry_expense_category("مغسلة")
    assert is_laundry_expense_category("مشتريات مغسلة")
    assert is_laundry_expense_category("Laundry supplies")
    assert not is_laundry_expense_category("تشغيل فندق")
    assert not is_laundry_expense_category("رواتب")


def test_laundry_pnl_revenue_minus_expenses(db):
    rt = HotelRoomType(name_ar="ستوديو مغسلة", base_price=Decimal("100"), is_active=True)
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"L-{uuid.uuid4().hex[:4]}",
        room_type_id=rt.id,
        property_id=1,
        is_active=True,
        name_ar="شقة مغسلة",
    )
    db.add(room)
    db.flush()
    today = date.today()
    booking = HotelBooking(
        reference=f"LN-{uuid.uuid4().hex[:8]}",
        record_kind=RecordKind.BOOKING,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="نزيل مغسلة",
        room_id=room.id,
        check_in=today,
        check_out=today + timedelta(days=1),
        adults=1,
        children=0,
        accommodation_total=Decimal("100"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("0"),
        booking_status=BookingStatus.CHECKED_IN,
        payment_status=BookingPaymentStatus.UNPAID,
    )
    db.add(booking)
    db.flush()
    now = datetime.now(timezone.utc)
    db.add(
        HotelBookingService(
            booking_id=booking.id,
            name_ar="فاتورة مغسلة #1",
            service_code="LAUNDRY",
            quantity=Decimal("1"),
            unit_price=Decimal("50"),
            line_total=Decimal("50"),
            charged_to_guest=True,
            created_at=now,
        )
    )
    pm = db.scalar(select(PaymentMethod).limit(1))
    if pm is None:
        pm = PaymentMethod(
            name_ar="نقد اختبار مغسلة",
            kind=PaymentMethodKind.CASH,
            is_active=True,
        )
        db.add(pm)
        db.flush()
    db.add(
        Purchase(
            payment_method_id=pm.id,
            kind=PurchaseKind.EXPENSE,
            amount=Decimal("12"),
            expense_category="مغسلة",
            supplier="صابون",
            note="مستلزمات مغسلة",
            created_at=now,
        )
    )
    dept = ensure_laundry_hr_department(db)
    emp = Employee(
        full_name_ar="عامل مغسلة",
        status=EmployeeStatus.ACTIVE,
        is_laundry_staff=True,
        department_id=dept.id,
        base_monthly_salary=Decimal("800"),
    )
    db.add(emp)
    db.flush()
    run = PayrollRun(
        period_year=now.year,
        period_month=now.month,
        status=PayrollStatus.PAID,
        business_domain="hotel",
        paid_at=now,
    )
    db.add(run)
    db.flush()
    db.add(
        PayrollEntry(
            run_id=run.id,
            employee_id=emp.id,
            base_salary=Decimal("800"),
            net_pay=Decimal("20"),
            paid_at=now,
        )
    )
    db.flush()

    report = build_laundry_pnl_report(db, date_from=today, date_to=today)
    assert report.revenue_total == Decimal("50.000")
    assert report.purchase_expense_total == Decimal("12.000")
    assert report.salary_expense_total == Decimal("20.000")
    assert report.expense_total == Decimal("32.000")
    assert report.net == Decimal("18.000")

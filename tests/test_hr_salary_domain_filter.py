"""Admin can filter restaurant vs hotel salaries and see domain salary totals."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB = f"./tests/test_hr_salary_domain_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ.setdefault("RUN_BACKGROUND_JOBS", "false")
os.environ.setdefault("SYNC_ENABLED", "false")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import Permission, Role, User  # noqa: E402
from modules.authz.service import hash_password  # noqa: E402
from modules.hr.models import EmployeeStatus, PayType  # noqa: E402
from modules.hr.service import (  # noqa: E402
    create_payroll_run,
    list_payroll_runs,
    total_active_monthly_salaries,
    upsert_employee,
)
from modules.authz.permissions import TREASURY_CLERK_ROLE_NAME_AR  # noqa: E402

REST_NAME = "موظف-مطعم-راتب"
HOTEL_NAME = "موظف-فندق-راتب"
SHARED_NAME = "موظف-مشترك-راتب"
SUSP_NAME = "موظف-مطعم-موقوف"


def _fresh() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def app_db():
    _fresh()
    app = create_app()
    with TestClient(app) as client:
        Session = get_session_factory()
        with Session() as session:
            yield client, session
            session.rollback()
    _fresh()


def _csrf(html: str) -> str:
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert token, html[:400]
    return token.group(1)


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> str:
    client.cookies.clear()
    page = client.get("/auth/login")
    resp = client.post(
        "/auth/login",
        data={"username": username, "password": password, "csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    dash = client.get("/dashboard", follow_redirects=True)
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', dash.text)
    return match.group(1) if match else ""


def _switch_view(client: TestClient, mode: str, csrf: str) -> None:
    resp = client.post(
        "/admin/view-mode",
        data={"mode": mode, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)


def _emp(db, *, name: str, domain: str, salary: str, status=EmployeeStatus.ACTIVE):
    return upsert_employee(
        db,
        emp_id=None,
        full_name_ar=name,
        job_title="موظف",
        national_id=None,
        phone=None,
        pay_type=PayType.MONTHLY,
        base_monthly_salary=Decimal(salary),
        hourly_rate=Decimal("0"),
        standard_hours_per_day=Decimal("8"),
        overtime_multiplier=Decimal("1.50"),
        status=status,
        hired_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        business_domain=domain,
    )


def _seed_staff(db) -> None:
    _emp(db, name=REST_NAME, domain="restaurant", salary="1000.000")
    _emp(db, name=HOTEL_NAME, domain="hotel", salary="2000.000")
    _emp(db, name=SHARED_NAME, domain="shared", salary="300.000")
    _emp(
        db,
        name=SUSP_NAME,
        domain="restaurant",
        salary="9999.000",
        status=EmployeeStatus.SUSPENDED,
    )
    db.commit()


def _grant_hr_view(db, user: User) -> None:
    perm = db.scalar(select(Permission).where(Permission.code == "hr:view"))
    assert perm is not None
    user.permission_grants.append(perm)


def _scoped_user(db, *, username: str, password: str, role_name: str, view_scope: str) -> None:
    role = db.scalar(select(Role).where(Role.name_ar == role_name))
    assert role is not None
    user = User(
        username=username,
        password_hash=hash_password(password),
        is_active=True,
        view_scope=view_scope,
    )
    user.roles.append(role)
    db.add(user)
    db.flush()
    _grant_hr_view(db, user)
    db.commit()


def test_total_active_monthly_salaries_restaurant_includes_shared(app_db):
    _, db = app_db
    _seed_staff(db)
    assert total_active_monthly_salaries(db, domain="restaurant") == Decimal("1300.000")


def test_total_active_monthly_salaries_hotel_includes_shared(app_db):
    _, db = app_db
    _seed_staff(db)
    assert total_active_monthly_salaries(db, domain="hotel") == Decimal("2300.000")


def test_total_active_monthly_salaries_none_sums_all_active(app_db):
    _, db = app_db
    _seed_staff(db)
    assert total_active_monthly_salaries(db, domain=None) == Decimal("3300.000")


def test_list_payroll_runs_filters_by_domain(app_db):
    _, db = app_db
    _seed_staff(db)
    uid = db.scalar(select(User.id).where(User.username == "admin"))
    rest = create_payroll_run(db, year=2026, month=11, user_id=uid, business_domain="restaurant")
    hotel = create_payroll_run(db, year=2026, month=11, user_id=uid, business_domain="hotel")
    db.commit()
    rest_ids = {r.id for r in list_payroll_runs(db, domain="restaurant")}
    hotel_ids = {r.id for r in list_payroll_runs(db, domain="hotel")}
    assert rest.id in rest_ids and hotel.id not in rest_ids
    assert hotel.id in hotel_ids and rest.id not in hotel_ids


def test_admin_employees_page_has_restaurant_and_hotel_salary_filters(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees")
    assert page.status_code == 200
    assert "domain=restaurant" in page.text
    assert "domain=hotel" in page.text
    assert "إجمالي الرواتب الشهرية الأساسية" in page.text


def test_admin_can_filter_restaurant_salaries_and_see_restaurant_total(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees?domain=restaurant")
    assert page.status_code == 200
    assert REST_NAME in page.text
    assert SHARED_NAME in page.text
    assert HOTEL_NAME not in page.text
    assert "1300.000" in page.text
    assert "2300.000" not in page.text


def test_admin_can_filter_hotel_salaries_even_when_view_mode_is_restaurant(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees?domain=hotel")
    assert page.status_code == 200
    assert HOTEL_NAME in page.text
    assert SHARED_NAME in page.text
    assert REST_NAME not in page.text
    assert "2300.000" in page.text


def test_admin_restaurant_filter_overrides_hotel_view_mode(app_db):
    client, db = app_db
    _seed_staff(db)
    csrf = _login(client)
    _switch_view(client, "hotel", csrf)
    page = client.get("/admin/employees?domain=restaurant")
    assert page.status_code == 200
    assert REST_NAME in page.text
    assert HOTEL_NAME not in page.text
    assert "1300.000" in page.text


def test_admin_payroll_page_has_domain_filters(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/payroll")
    assert page.status_code == 200
    assert "domain=restaurant" in page.text
    assert "domain=hotel" in page.text


def test_admin_can_filter_payroll_runs_by_restaurant_and_hotel(app_db):
    client, db = app_db
    _seed_staff(db)
    uid = db.scalar(select(User.id).where(User.username == "admin"))
    rest = create_payroll_run(db, year=2026, month=10, user_id=uid, business_domain="restaurant")
    hotel = create_payroll_run(db, year=2026, month=10, user_id=uid, business_domain="hotel")
    db.commit()
    _login(client)
    rest_page = client.get("/admin/payroll?domain=restaurant")
    hotel_page = client.get("/admin/payroll?domain=hotel")
    assert rest_page.status_code == 200 and hotel_page.status_code == 200
    assert f"/admin/payroll/{rest.id}" in rest_page.text
    assert f"/admin/payroll/{hotel.id}" not in rest_page.text
    assert f"/admin/payroll/{hotel.id}" in hotel_page.text
    assert f"/admin/payroll/{rest.id}" not in hotel_page.text


def test_unauthenticated_employees_and_payroll_redirect_to_login(app_db):
    client, _ = app_db
    for path in ("/admin/employees", "/admin/payroll"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code in (302, 303)
        assert "/auth/login" in (resp.headers.get("location") or "")


def test_restaurant_scoped_user_cannot_open_hotel_salaries_via_query(app_db):
    client, db = app_db
    _seed_staff(db)
    _scoped_user(
        db,
        username="rest_hr",
        password="resthr123",
        role_name=TREASURY_CLERK_ROLE_NAME_AR,
        view_scope="restaurant",
    )
    _login(client, "rest_hr", "resthr123")
    page = client.get("/admin/employees?domain=hotel")
    assert page.status_code == 200
    assert REST_NAME in page.text
    assert HOTEL_NAME not in page.text
    assert "1300.000" in page.text
    assert "domain=hotel" not in page.text


def test_hotel_scoped_user_cannot_open_restaurant_salaries_via_query(app_db):
    client, db = app_db
    _seed_staff(db)
    _scoped_user(
        db,
        username="hotel_hr",
        password="hotelhr123",
        role_name=TREASURY_CLERK_ROLE_NAME_AR,
        view_scope="hotel",
    )
    _login(client, "hotel_hr", "hotelhr123")
    page = client.get("/admin/employees?domain=restaurant")
    assert page.status_code == 200
    assert HOTEL_NAME in page.text
    assert REST_NAME not in page.text
    assert "2300.000" in page.text
    assert "domain=restaurant" not in page.text


def test_invalid_domain_query_falls_back_without_500(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees?domain=warehouse")
    assert page.status_code == 200
    assert REST_NAME in page.text
    assert HOTEL_NAME not in page.text
    assert "1300.000" in page.text


def test_suspended_employee_listed_but_excluded_from_salary_total(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees?domain=restaurant")
    assert SUSP_NAME in page.text
    assert "1300.000" in page.text
    assert "11299.000" not in page.text


def test_admin_payroll_create_follows_hotel_list_filter(app_db):
    client, db = app_db
    _seed_staff(db)
    csrf = _login(client)
    page = client.get("/admin/payroll?domain=hotel")
    assert page.status_code == 200
    assert 'name="business_domain" value="hotel"' in page.text
    resp = client.post(
        "/admin/payroll/new",
        data={
            "period_year": "2026",
            "period_month": "9",
            "business_domain": "hotel",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    loc = resp.headers.get("location") or ""
    assert loc.startswith("/admin/payroll/")
    run_id = int(loc.split("/admin/payroll/")[1].split("?")[0])
    from modules.hr.service import get_payroll_run

    run = get_payroll_run(db, run_id)
    assert run is not None
    assert run.business_domain == "hotel"


def test_department_filter_keeps_salary_domain_query(app_db):
    client, db = app_db
    _seed_staff(db)
    _login(client)
    page = client.get("/admin/employees?domain=restaurant")
    assert page.status_code == 200
    assert "domain=restaurant" in page.text
    filtered = client.get("/admin/employees?domain=restaurant&department_id=0")
    assert filtered.status_code == 200
    assert REST_NAME in filtered.text
    assert HOTEL_NAME not in filtered.text
    assert "1300.000" in filtered.text

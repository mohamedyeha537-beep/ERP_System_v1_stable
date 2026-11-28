"""عتبة OTP لإلغاء المطبخ."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_void_otp_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.security.supervisor_otp import (  # noqa: E402
    void_otp_min_amount,
    void_otp_required_for,
)
from modules.settings.service import set_setting  # noqa: E402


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


def test_full_sale_always_requires_otp_when_policy_on(db) -> None:
    set_setting(db, "otp_require_pos_void", "1")
    assert void_otp_required_for(db, is_full_sale=True, amount=Decimal("1")) is True


def test_line_below_threshold_skips_otp(db) -> None:
    set_setting(db, "otp_require_pos_void", "1")
    set_setting(db, "void_otp_min_amount", "50")
    assert void_otp_min_amount(db) == Decimal("50.000")
    assert void_otp_required_for(db, is_full_sale=False, amount=Decimal("49.999")) is False
    assert void_otp_required_for(db, is_full_sale=False, amount=Decimal("50")) is True


def test_policy_off_skips_all(db) -> None:
    set_setting(db, "otp_require_pos_void", "0")
    assert void_otp_required_for(db, is_full_sale=True, amount=Decimal("999")) is False
    assert void_otp_required_for(db, is_full_sale=False, amount=Decimal("999")) is False

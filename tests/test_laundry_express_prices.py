"""أسعار المغسلة المستعجلة لكل خيار على الصنف."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_laundry_express_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.hotel.laundry_models import LAUNDRY_OPTION_WASH  # noqa: E402
from modules.hotel.laundry_service import (  # noqa: E402
    LaundryCartLine,
    LaundryError,
    item_enabled_options,
    item_option_price,
    save_laundry_item,
    _parse_cart_lines,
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


def test_admin_saves_express_prices_per_option(db):
    item = save_laundry_item(
        db,
        name_ar="قميص اختبار",
        price_wash="8",
        price_press="5",
        price_wash_press="12",
        price_wash_express="12",
        price_press_express="8",
        price_wash_press_express="18",
    )
    db.flush()
    assert item_option_price(item, LAUNDRY_OPTION_WASH) == Decimal("8.000")
    assert item_option_price(item, LAUNDRY_OPTION_WASH, express=True) == Decimal(
        "12.000"
    )
    opts = item_enabled_options(item)
    wash = next(o for o in opts if o["key"] == LAUNDRY_OPTION_WASH)
    assert wash["express_available"] is True
    assert wash["express_price"] == Decimal("12.000")


def test_express_requires_normal_price(db):
    with pytest.raises(LaundryError, match="مستعجل"):
        save_laundry_item(
            db,
            name_ar="خطأ",
            price_wash=None,
            price_press="5",
            price_wash_express="10",
        )


def test_parse_cart_express_flag():
    lines = _parse_cart_lines(
        [{"item_id": 1, "option": "wash", "quantity": 2, "express": True}]
    )
    assert lines[0].express is True
    assert lines[0].quantity == Decimal("2")


def test_cart_line_dataclass_default_not_express():
    row = LaundryCartLine(item_id=1, option="wash", quantity=Decimal("1"))
    assert row.express is False

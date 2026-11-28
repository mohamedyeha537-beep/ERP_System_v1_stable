"""بوابات مجال المراسلة + وحدات الإشعارات."""
from __future__ import annotations

import os
import uuid

os.environ["DATABASE_URL"] = f"sqlite:///./tests/test_domain_gates_{uuid.uuid4().hex[:8]}.db"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.messaging.domain_gates import (  # noqa: E402
    domain_disabled_reason,
    is_messaging_domain_enabled,
)
from modules.messaging.models import MessageOutboxStatus  # noqa: E402
from modules.messaging.outbox import enqueue_message  # noqa: E402
from modules.notifications.module_settings import (  # noqa: E402
    is_event_module_enabled,
    module_for_event_key,
    set_module_group_enabled,
    set_notification_module_enabled,
)
from modules.settings.service import set_setting  # noqa: E402


def _db():
    reset_engine()
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    reset_engine()


def test_module_for_hotel_claim_vs_booking():
    assert module_for_event_key("hotel.balance_claim") == "hotel_claims"
    assert module_for_event_key("hotel.company_balance_summary") == "hotel_claims"
    assert module_for_event_key("hotel.booking_confirmed") == "hotel_bookings"
    assert module_for_event_key("hotel.check_in_welcome") == "hotel_bookings"
    assert module_for_event_key("hotel.room_cleaning") == "hotel_ops"
    assert module_for_event_key("order.created") == "orders"


def test_domain_hotel_off_blocks_hotel_events():
    for db in _db():
        set_setting(db, "messaging_enabled", "1")
        set_setting(db, "messaging_domain_hotel_enabled", "0")
        set_setting(db, "messaging_domain_restaurant_enabled", "1")
        db.flush()
        assert not is_messaging_domain_enabled(db, event_type="hotel.balance_claim")
        assert is_messaging_domain_enabled(db, event_type="order.created")
        reason = domain_disabled_reason(db, event_type="hotel.balance_claim")
        assert reason and "الفندق" in reason


def test_enqueue_cancels_when_hotel_domain_off():
    for db in _db():
        set_setting(db, "messaging_enabled", "1")
        set_setting(db, "messaging_domain_hotel_enabled", "0")
        db.flush()
        row = enqueue_message(
            db,
            body="مطالبة اختبار",
            channel="whatsapp",
            phone="0910000000",
            event_type="hotel.balance_claim",
        )
        assert row.status == MessageOutboxStatus.CANCELLED.value
        assert row.error_message and "الفندق" in row.error_message


def test_hotel_claims_module_off():
    for db in _db():
        set_setting(db, "messaging_enabled", "1")
        set_setting(db, "messaging_domain_hotel_enabled", "1")
        set_notification_module_enabled(db, "hotel_claims", enabled=False)
        db.flush()
        assert not is_event_module_enabled(db, "hotel.balance_claim")
        assert is_event_module_enabled(db, "hotel.booking_confirmed")
        row = enqueue_message(
            db,
            body="مطالبة",
            channel="whatsapp",
            phone="0910000000",
            event_type="hotel.balance_claim",
        )
        assert row.status == MessageOutboxStatus.CANCELLED.value


def test_group_toggle_hotel_all_off():
    for db in _db():
        set_module_group_enabled(db, "hotel", enabled=False)
        db.flush()
        assert not is_event_module_enabled(db, "hotel.balance_claim")
        assert not is_event_module_enabled(db, "hotel.booking_confirmed")
        assert not is_event_module_enabled(db, "hotel.room_cleaning")
        assert is_event_module_enabled(db, "order.created")

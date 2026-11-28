"""جلسة مشرف KDS + إعداد هاتف تأخير المطبخ."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.kds import delay_notify, supervisor_session


def test_kds_supervisor_unlock_and_lock():
    request = SimpleNamespace(session={})
    assert supervisor_session.kds_supervisor_unlocked(request) is False

    supervisor_session.unlock_kds_supervisor(
        request, employee_id=7, display_name="مشرف تجريبي", ttl_minutes=20
    )
    assert supervisor_session.kds_supervisor_unlocked(request) is True
    assert supervisor_session.kds_supervisor_label(request) == "مشرف تجريبي"

    supervisor_session.lock_kds_supervisor(request)
    assert supervisor_session.kds_supervisor_unlocked(request) is False
    assert supervisor_session.kds_supervisor_label(request) == ""


def test_kds_supervisor_expires():
    request = SimpleNamespace(session={})
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    request.session[supervisor_session._SESSION_UNTIL] = past
    request.session[supervisor_session._SESSION_NAME] = "قديم"
    assert supervisor_session.kds_supervisor_unlocked(request) is False


def test_kitchen_delay_phone_prefers_dedicated_setting(monkeypatch):
    db = MagicMock()

    def fake_get(db_arg, key, default=""):
        return {
            "kitchen_delay_whatsapp_phone": "0911111111",
            "messaging_admin_phone": "0922222222",
        }.get(key, default)

    monkeypatch.setattr(delay_notify, "get_setting", fake_get)
    assert delay_notify.kitchen_delay_notify_phone(db) == "0911111111"


def test_kitchen_delay_phone_falls_back_to_admin(monkeypatch):
    db = MagicMock()

    def fake_get(db_arg, key, default=""):
        return {
            "kitchen_delay_whatsapp_phone": "",
            "messaging_admin_phone": "0922222222",
        }.get(key, default)

    monkeypatch.setattr(delay_notify, "get_setting", fake_get)
    assert delay_notify.kitchen_delay_notify_phone(db) == "0922222222"

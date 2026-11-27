"""اختبارات مزامنة أوفلاين/أونلاين."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_sync_{uuid.uuid4().hex[:8]}.db"


def _apply_sync_env() -> None:
    """إعادة ضبط env قبل كل اختبار — يمنع تلوث DATABASE_URL من ملفات اختبار أخرى."""
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    os.environ["SECRET_KEY"] = "test-secret-key-32-characters-long"
    os.environ["DEFAULT_ADMIN_USERNAME"] = "admin"
    os.environ["DEFAULT_ADMIN_PASSWORD"] = "admin123"
    os.environ["SYNC_ENABLED"] = "true"
    os.environ["SYNC_SITE_ID"] = "site-test"
    os.environ["ONLINE_SYNC_API_KEY"] = "sync-key-123"
    os.environ.setdefault("SYNC_PULL_ENABLED", "true")


_apply_sync_env()

from app.main import create_app
from infra.config import get_settings
from infra.db import reset_engine


def _fresh_db() -> None:
    _apply_sync_env()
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
    _fresh_db()
    app = create_app()
    with TestClient(app) as c:
        yield c
    reset_engine()
    get_settings.cache_clear()


def _csrf(client: TestClient) -> str:
    import re

    page = client.get("/auth/login")
    m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert m
    return m.group(1)


def _login(client: TestClient) -> None:
    response = client.post(
        "/auth/login",
        data={
            "username": "admin",
            "password": "admin123",
            "csrf_token": _csrf(client),
        },
        follow_redirects=False,
    )
    assert response.status_code == 302


def test_sync_status_shows_pending_event(client: TestClient) -> None:
    """إنشاء صنف محلي يُسجّل حدث مزامنة واحد."""
    _login(client)
    assert get_settings().sync_enabled is True
    response = client.post(
        "/catalog/products/new",
        data={
            "csrf_token": _csrf(client),
            "name_ar": f"صنف مزامنة {uuid.uuid4().hex[:6]}",
            "sell_price": "10.000",
            "kind": "FINAL_SELLABLE",
            "unit": "قطعة",
            "is_active": "on",
            "show_in_pos": "on",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text[:500]

    status = client.get("/admin/sync/status")
    assert status.status_code == 200
    data = status.json()
    assert data["enabled"] is True
    assert data["site_id"] == "site-test"
    assert data["pending_count"] >= 1, data


def test_sync_push_applies_remote_product_and_sale(client: TestClient) -> None:
    """السيرفر المركزي يستقبل منتج وفاتورة من موقع بعيد ويطبقها."""
    product_payload = (
        '{"id": 10, "name_ar": "صنف بعيد", "sku": "", "barcode": null, "unit": "قطعة", "kind": "FINAL_SELLABLE", '
        '"sell_price": "20.000", "reorder_level": "0", "is_active": true, "show_in_pos": true, '
        '"direct_purchase_enabled": true, "notes": null, "category_id": null, "sales_warehouse_id": null, '
        '"kitchen_department_id": null, "kitchen_section_id": null, "image_filename": null, '
        '"line_modifier_presets": null, "expiry_tracked": false, "expiry_production_date": null, '
        '"expiry_date": null, "expiry_warn_days": 7, "price_linked_to_bom": false, "bom_markup_pct": null, '
        '"reference_unit_cost": null}'
    )
    sale_payload = (
        '{"id": 99, "ref": "ORD-99", "status": "COMPLETED", "source": "ONLINE", "business_domain": "general", '
        '"total": "40.000", "lines": [{"product_id": 10, "quantity": 2}]}'
    )

    r1 = client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "p10",
                    "site_id": "remote-site",
                    "action": "INSERT",
                    "table_name": "products",
                    "record_id": "10",
                    "payload_json": product_payload,
                    "source_updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ]
        },
        headers={"X-Sync-API-Key": "sync-key-123"},
    )
    assert r1.status_code == 200
    assert r1.json()["results"][0]["applied"] is True

    r2 = client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "s99",
                    "site_id": "remote-site",
                    "action": "INSERT",
                    "table_name": "sales",
                    "record_id": "99",
                    "payload_json": sale_payload,
                    "source_updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ]
        },
        headers={"X-Sync-API-Key": "sync-key-123"},
    )
    assert r2.status_code == 200
    assert r2.json()["results"][0]["applied"] is True


def test_sync_pull_returns_remote_events(client: TestClient) -> None:
    """`/api/sync/pull` يرجع أحداث المواقع الأخرى للموقع الطالب."""
    product_payload = (
        '{"id": 11, "name_ar": "صنف آخر", "sku": "", "barcode": null, "unit": "قطعة", "kind": "FINAL_SELLABLE", '
        '"sell_price": "5.000", "reorder_level": "0", "is_active": true, "show_in_pos": true, '
        '"direct_purchase_enabled": true, "notes": null, "category_id": null, "sales_warehouse_id": null, '
        '"kitchen_department_id": null, "kitchen_section_id": null, "image_filename": null, '
        '"line_modifier_presets": null, "expiry_tracked": false, "expiry_production_date": null, '
        '"expiry_date": null, "expiry_warn_days": 7, "price_linked_to_bom": false, "bom_markup_pct": null, '
        '"reference_unit_cost": null}'
    )
    client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "p11",
                    "site_id": "another-site",
                    "action": "INSERT",
                    "table_name": "products",
                    "record_id": "11",
                    "payload_json": product_payload,
                    "source_updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ]
        },
        headers={"X-Sync-API-Key": "sync-key-123"},
    )

    response = client.post(
        "/api/sync/pull",
        json={"last_event_id": None, "limit": 10},
        headers={"X-Sync-API-Key": "sync-key-123"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["has_more"] is False
    events = data["events"]
    assert len(events) >= 1
    assert any(e["site_id"] != "site-test" for e in events)


def test_sync_push_rejects_invalid_key(client: TestClient) -> None:
    response = client.post(
        "/api/sync/push",
        json={"events": []},
        headers={"X-Sync-API-Key": "wrong-key"},
    )
    assert response.status_code == 401


def test_laundry_and_pricing_tables_are_tracked() -> None:
    from modules.sync.desktop_config import REFERENCE_TABLES
    from modules.sync.service import TRACKED_TABLES

    assert "hotel_laundry_items" in TRACKED_TABLES
    assert "hotel_rooms" in TRACKED_TABLES
    assert "hotel_room_types" in TRACKED_TABLES
    assert "hotel_laundry_items" in REFERENCE_TABLES


def test_pull_remote_follows_has_more_pages(monkeypatch) -> None:
    """السحب يجب أن يمر على كل صفحات has_more وليس دفعة واحدة فقط."""
    from modules.sync import client as sync_client

    pages = [
        {
            "events": [
                {
                    "event_id": "e1",
                    "site_id": "baytak-central",
                    "action": "UPDATE",
                    "table_name": "customers",
                    "record_id": "1",
                    "payload_json": '{"id": 1, "name": "A"}',
                    "source_updated_at": "2026-11-26T10:00:00+00:00",
                }
            ],
            "has_more": True,
        },
        {
            "events": [
                {
                    "event_id": "e2",
                    "site_id": "baytak-central",
                    "action": "UPDATE",
                    "table_name": "customers",
                    "record_id": "2",
                    "payload_json": '{"id": 2, "name": "B"}',
                    "source_updated_at": "2026-11-26T10:01:00+00:00",
                }
            ],
            "has_more": False,
        },
    ]
    calls = {"n": 0}

    def fake_post(url, payload, api_key):  # noqa: ARG001
        idx = min(calls["n"], len(pages) - 1)
        calls["n"] += 1
        return pages[idx]

    class _State:
        last_event_id = None

    class _DB:
        info: dict = {}

        def scalar(self, *_a, **_k):
            return None

        def add(self, *_a, **_k):
            return None

        def flush(self):
            return None

        def commit(self):
            return None

        def rollback(self):
            return None

    monkeypatch.setenv("ONLINE_SYNC_URL", "https://example.test")
    monkeypatch.setenv("ONLINE_SYNC_API_KEY", "sync-key-123")
    monkeypatch.setenv("SYNC_PULL_ENABLED", "true")
    monkeypatch.setenv("SYNC_ENABLED", "true")
    from infra.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr(sync_client, "_http_post", fake_post)
    monkeypatch.setattr(sync_client, "_base_url", lambda: "https://example.test")
    monkeypatch.setattr(sync_client, "get_or_create_sync_state", lambda db, site: _State())
    monkeypatch.setattr(sync_client, "get_site_id", lambda: "site-test")
    monkeypatch.setattr(sync_client, "update_sync_state", lambda *a, **k: None)
    monkeypatch.setattr(sync_client, "apply_remote_event", lambda db, ev: (True, "ok"))

    applied, err = sync_client.pull_remote(_DB())
    assert err is None
    assert calls["n"] == 2
    assert applied == 2


def test_configured_label_offline_mode_is_not_incomplete() -> None:
    """عند إطفاء المزامنة: لا نعرض «غير مكتمل» — الأوفلاين المحلي هو الوضع الصحيح."""
    from modules.sync.service import configured_label_ar

    assert "غير مطلوب" in configured_label_ar(enabled=False, configured=False)
    assert "جاهز" == configured_label_ar(enabled=True, configured=True)
    assert "غير مكتمل" in configured_label_ar(enabled=True, configured=False)


def test_admin_sync_trigger_requires_csrf_and_returns_json(client: TestClient) -> None:
    """زر المزامنة يجب أن يعمل مع CSRF ويُرجع JSON (لا إعادة توجيه صامتة)."""
    _login(client)
    bare = client.post("/admin/sync/trigger", follow_redirects=False)
    assert bare.status_code in (303, 403)

    page = client.get("/admin/sync")
    assert page.status_code == 200
    import re

    m = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
    assert m, page.text[:300]
    ok = client.post(
        "/admin/sync/trigger",
        headers={"X-CSRF-Token": m.group(1), "Accept": "application/json"},
    )
    assert ok.status_code == 200
    data = ok.json()
    assert "pushed" in data and "pulled" in data


def test_sync_http_post_sets_non_urllib_user_agent(monkeypatch) -> None:
    """Cloudflare 1010 يحظر Python-urllib — يجب إرسال User-Agent مسمّى."""
    from modules.sync import client as sync_client

    captured: dict = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(req, timeout=15):  # noqa: ARG001
        captured["ua"] = req.get_header("User-agent") or req.get_header("User-Agent")
        captured["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(sync_client.urllib.request, "urlopen", fake_urlopen)
    out = sync_client._http_post("https://example.test/api/sync/push", {"events": []}, "k")
    assert out == {"ok": True}
    assert captured["ua"]
    assert not str(captured["ua"]).startswith("Python-urllib")
    assert "POS2-SyncClient" in str(captured["ua"])


def test_stale_remote_checked_in_does_not_undo_local_checkout(client: TestClient) -> None:
    """حدث قديم CHECKED_IN من الأونلاين لا يعيد نزيلًا بعد تسجيل خروج محلي."""
    import json

    from infra.db import get_session_factory
    from datetime import date

    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="901-sync",
            nightly_price=100,
            physical_status=RoomPhysicalStatus.DIRTY,
            guest_name=None,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference=f"SYNCTEST-{uuid.uuid4().hex[:8]}",
            room_id=room.id,
            guest_name="نزيل تجريبي",
            booking_status=BookingStatus.CHECKED_OUT,
            check_in=date(2026, 11, 26),
            check_out=date(2026, 11, 27),
            checked_out_at=datetime(2026, 11, 27, 13, 48, 51, tzinfo=timezone.utc),
            updated_at=datetime(2026, 11, 27, 13, 48, 51, tzinfo=timezone.utc),
        )
        db.add(booking)
        db.commit()
        booking_id = booking.id
        room_id = room.id

        stale = SyncIncomingEvent(
            event_id="stale-checkout-undo-1",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(booking_id),
            payload_json=json.dumps(
                {
                    "id": booking_id,
                    "room_id": room_id,
                    "guest_name": "نزيل تجريبي",
                    "booking_status": "CHECKED_IN",
                    "checked_out_at": None,
                    "updated_at": "2026-11-26T13:01:10",
                },
                ensure_ascii=False,
            ),
            source_updated_at=datetime(2026, 11, 26, 13, 1, 10, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, stale)
        assert ok is True
        assert "skip" in msg.lower() or "stale" in msg.lower()
        db.refresh(booking)
        assert booking.booking_status == BookingStatus.CHECKED_OUT
        assert booking.checked_out_at is not None
    finally:
        db.close()


def test_newer_remote_checkout_wins_over_older_local_checkin(client: TestClient) -> None:
    """إذا كان الأونلاين أحدث (مغادرة) يُطبَّق على المحلي الأقدم (إقامة)."""
    import json
    from datetime import date

    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="903-sync",
            nightly_price=70,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            guest_name="قديم",
            is_active=True,
            updated_at=datetime(2026, 11, 26, 10, 0, 0, tzinfo=timezone.utc),
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference=f"SYNCTEST-NEW-{uuid.uuid4().hex[:8]}",
            room_id=room.id,
            guest_name="قديم",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 11, 25),
            check_out=date(2026, 11, 28),
            updated_at=datetime(2026, 11, 26, 10, 0, 0, tzinfo=timezone.utc),
        )
        db.add(booking)
        db.commit()
        bid = booking.id

        newer = SyncIncomingEvent(
            event_id="newer-remote-checkout-1",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(bid),
            payload_json=json.dumps(
                {
                    "id": bid,
                    "room_id": room.id,
                    "guest_name": "قديم",
                    "booking_status": "CHECKED_OUT",
                    "checked_out_at": "2026-11-27T15:00:00+00:00",
                    "updated_at": "2026-11-27T15:00:00+00:00",
                },
                ensure_ascii=False,
            ),
            source_updated_at=datetime(2026, 11, 27, 15, 0, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, newer)
        assert ok is True
        assert "skip" not in msg.lower()
        db.refresh(booking)
        assert booking.booking_status == BookingStatus.CHECKED_OUT
        assert booking.checked_out_at is not None
    finally:
        db.close()


def test_reference_snapshot_does_not_overwrite_room_occupancy(client: TestClient) -> None:
    """تحديث أسعار الشقق من السحابة لا يعيد physical_status/guest_name."""
    import json

    from infra.db import get_session_factory
    from modules.hotel.booking_models import RoomPhysicalStatus
    from modules.hotel.models import HotelRoom
    from modules.sync.bootstrap import apply_reference_snapshot
    from modules.sync.desktop_config import strip_operational_room_fields

    cleaned = strip_operational_room_fields(
        {
            "id": 1,
            "number": "101",
            "nightly_price": "150.000",
            "physical_status": "OCCUPIED",
            "guest_name": "نزيل",
        }
    )
    assert "physical_status" not in cleaned
    assert "guest_name" not in cleaned
    assert cleaned["nightly_price"] == "150.000"

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="902-sync",
            nightly_price=80,
            physical_status=RoomPhysicalStatus.DIRTY,
            guest_name=None,
            is_active=True,
        )
        db.add(room)
        db.commit()
        rid = room.id
        applied = apply_reference_snapshot(
            db,
            {
                "hotel_rooms": [
                    {
                        "id": rid,
                        "number": "902-sync",
                        "nightly_price": "99.000",
                        "physical_status": "OCCUPIED",
                        "guest_name": "يجب ألا يُطبَّق",
                        "updated_at": "2026-11-20T10:00:00",
                    }
                ]
            },
        )
        assert applied >= 1
        db.refresh(room)
        assert room.physical_status == RoomPhysicalStatus.DIRTY
        assert room.guest_name is None
        assert str(room.nightly_price).startswith("99")
    finally:
        db.close()

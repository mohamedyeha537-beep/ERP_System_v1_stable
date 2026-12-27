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
    os.environ["SYNC_BOOKING_AUTHORITY"] = "local"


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

    from datetime import timedelta
    from decimal import Decimal

    now = datetime.now(timezone.utc)
    newer = (now + timedelta(minutes=5)).isoformat()
    older = (now - timedelta(hours=5)).isoformat()
    update_payload = (
        '{"id": 99, "status": "COMPLETED", "source": "ONLINE", "total": "55.000", '
        '"lines": [{"id": 1, "product_id": 10, "quantity": 2, "unit_price": "27.500", "line_total": "55.000"}]}'
    )
    updated = client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "s99-new",
                    "site_id": "remote-site",
                    "action": "UPDATE",
                    "table_name": "sales",
                    "record_id": "99",
                    "payload_json": update_payload,
                    "source_updated_at": newer,
                }
            ]
        },
        headers={"X-Sync-API-Key": "sync-key-123"},
    )
    assert updated.status_code == 200
    assert updated.json()["results"][0]["applied"] is True
    assert "updated" in updated.json()["results"][0]["message"]

    stale = client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "s99-old",
                    "site_id": "remote-site",
                    "action": "UPDATE",
                    "table_name": "sales",
                    "record_id": "99",
                    "payload_json": update_payload.replace("55.000", "10.000"),
                    "source_updated_at": older,
                }
            ]
        },
        headers={"X-Sync-API-Key": "sync-key-123"},
    )
    assert stale.status_code == 200
    assert "stale" in stale.json()["results"][0]["message"]

    from infra.db import get_session_factory
    from modules.sales.models import Sale

    db = get_session_factory()()
    try:
        sale = db.query(Sale).filter(Sale.external_order_id == "remote-site:99").one()
        assert sale.total == Decimal("55.000")
    finally:
        db.close()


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


def test_sync_push_accepts_raw_json_body_bytes(client: TestClient) -> None:
    """POST body عبر content= (مثل urllib العميل) لا يجب أن يعطي 400 parse body."""
    import json

    product_payload = (
        '{"id": 42, "name_ar": "صنف خام", "sku": "", "barcode": null, "unit": "قطعة", '
        '"kind": "FINAL_SELLABLE", "sell_price": "3.000", "reorder_level": "0", '
        '"is_active": true, "show_in_pos": true, "direct_purchase_enabled": true, '
        '"notes": null, "category_id": null, "sales_warehouse_id": null, '
        '"kitchen_department_id": null, "kitchen_section_id": null, "image_filename": null, '
        '"line_modifier_presets": null, "expiry_tracked": false, "expiry_production_date": null, '
        '"expiry_date": null, "expiry_warn_days": 7, "price_linked_to_bom": false, '
        '"bom_markup_pct": null, "reference_unit_cost": null}'
    )
    payload = {
        "events": [
            {
                "event_id": f"raw-{uuid.uuid4().hex[:8]}",
                "site_id": "remote-site",
                "action": "INSERT",
                "table_name": "products",
                "record_id": "42",
                "payload_json": product_payload,
                "source_updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    response = client.post(
        "/api/sync/push",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Sync-API-Key": "sync-key-123",
        },
    )
    assert response.status_code == 200, response.text[:400]
    assert "error parsing the body" not in response.text
    assert response.json()["results"][0]["event_id"].startswith("raw-")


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

        def begin_nested(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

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


def test_newer_remote_checkout_does_not_override_local_booking(client: TestClient) -> None:
    """مغادرة أحدث على اللايف تُطبَّق لأن الوقت الأحدث هو المعتمد."""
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
                    "checked_out_at": "2026-12-01T15:00:00+00:00",
                    "updated_at": "2026-12-01T15:00:00+00:00",
                },
                ensure_ascii=False,
            ),
            source_updated_at=datetime(2026, 12, 1, 15, 0, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, newer)
        assert ok is True, msg
        assert "applied" in msg.lower()
        db.refresh(booking)
        assert booking.booking_status == BookingStatus.CHECKED_OUT
        assert booking.checked_out_at is not None
    finally:
        db.close()


def test_newer_remote_price_does_not_reduce_local_payments(client: TestClient) -> None:
    """تعديل حجز أحدث على اللايف يحل محل السعر والمدفوع الأقدم."""
    import json
    from datetime import date
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="904-sync",
            nightly_price=100,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference=f"SYNCTEST-PAY-{uuid.uuid4().hex[:8]}",
            room_id=room.id,
            guest_name="نزيل دفع",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 11, 20),
            check_out=date(2026, 11, 28),
            nightly_rate=Decimal("490.000"),
            paid_amount=Decimal("3682.000"),
            updated_at=datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc),
        )
        db.add(booking)
        db.commit()
        bid = booking.id

        remote = SyncIncomingEvent(
            event_id="newer-price-keep-paid",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(bid),
            payload_json=json.dumps(
                {
                    "id": bid,
                    "room_id": room.id,
                    "guest_name": "نزيل دفع",
                    "booking_status": "CHECKED_IN",
                    "nightly_rate": "450.000",
                    "accommodation_total": "3600.000",
                    "paid_amount": "1000.000",
                    "updated_at": "2026-12-01T10:00:00+00:00",
                }
            ),
            source_updated_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        assert ok is True, msg
        assert "applied" in msg.lower()
        db.refresh(booking)
        assert booking.nightly_rate == Decimal("450.000")
        assert booking.paid_amount == Decimal("1000.000")
        assert booking.booking_status == BookingStatus.CHECKED_IN
    finally:
        db.close()


def test_stale_remote_still_merges_live_prices(client: TestClient) -> None:
    """تعديل حجز على اللايف لا يغيّر سعر الإقامة ولا حالة الحجز المحلي."""
    import json
    from datetime import date
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="905-sync",
            nightly_price=100,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference=f"SYNCTEST-STALEPRICE-{uuid.uuid4().hex[:8]}",
            room_id=room.id,
            guest_name="نزيل",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 11, 20),
            check_out=date(2026, 11, 28),
            nightly_rate=Decimal("490.000"),
            paid_amount=Decimal("500.000"),
            updated_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
        )
        db.add(booking)
        db.commit()
        bid = booking.id
        remote = SyncIncomingEvent(
            event_id="stale-price-merge",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id=str(bid),
            payload_json=json.dumps(
                {
                    "id": bid,
                    "booking_status": "CHECKED_OUT",
                    "nightly_rate": "400.000",
                    "paid_amount": "0",
                    "updated_at": "2026-11-27T08:00:00+00:00",
                }
            ),
            source_updated_at=datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        assert ok is True, msg
        assert "skip" in msg.lower()
        db.refresh(booking)
        assert booking.booking_status == BookingStatus.CHECKED_IN
        assert booking.paid_amount == Decimal("500.000")
        assert booking.nightly_rate == Decimal("490.000")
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


def test_live_room_charge_keeps_amount_and_local_payment(client: TestClient) -> None:
    """قيد مطعم من اللايف يُضاف بمبلغه، ودفع الحجز المحلي لا يُنقص."""
    import json
    from datetime import date
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomCharge, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="906-sync",
            nightly_price=100,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference=f"SYNCTEST-CHG-{uuid.uuid4().hex[:8]}",
            room_id=room.id,
            guest_name="نزيل مطعم",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 11, 20),
            check_out=date(2026, 11, 28),
            nightly_rate=Decimal("490.000"),
            paid_amount=Decimal("3682.000"),
        )
        db.add(booking)
        db.commit()

        def _charge(event_id: str, guest: str, sale_id: int) -> SyncIncomingEvent:
            return SyncIncomingEvent(
                event_id=event_id,
                site_id="baytak-central",
                action="INSERT",
                table_name="hotel_room_charges",
                record_id="None",
                payload_json=json.dumps(
                    {
                        "id": None,
                        "sale_id": sale_id,
                        "room_id": room.id,
                        "booking_id": booking.id,
                        "guest_amount": guest,
                        "company_amount": "0",
                        "service_code": "POS_RESTAURANT",
                        "folio_side": "GUEST",
                        "is_settled": False,
                    }
                ),
                source_updated_at=datetime(2026, 11, 27, 18, 28, tzinfo=timezone.utc),
            )

        ok, msg = apply_remote_event(db, _charge("chg-93", "93.000", 8509))
        assert ok is True, msg
        ok2, msg2 = apply_remote_event(db, _charge("chg-40", "40.000", 8510))
        assert ok2 is True, msg2
        db.commit()
        from sqlalchemy import select

        rows = list(
            db.scalars(select(RoomCharge).where(RoomCharge.booking_id == booking.id)).all()
        )
        guests = sorted(Decimal(str(r.guest_amount)) for r in rows)
        assert guests == [Decimal("40.000"), Decimal("93.000")]
        db.refresh(booking)
        assert booking.paid_amount == Decimal("3682.000")
    finally:
        db.close()


def test_customer_without_phone_can_be_pulled(client: TestClient) -> None:
    """عميل من اللايف بلا هاتف لا يوقف الصفحة ولا يُمسح لاحقاً بسبب استعلام."""
    import json

    from infra.db import get_session_factory
    from modules.customers.models import Customer
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event
    from sqlalchemy import select

    Session = get_session_factory()
    db = Session()
    try:
        remote = SyncIncomingEvent(
            event_id="cust-no-phone",
            site_id="baytak-central",
            action="INSERT",
            table_name="customers",
            record_id="474",
            payload_json=json.dumps(
                {"id": 474, "phone": None, "name": "بدون هاتف", "is_active": True}
            ),
            source_updated_at=datetime(2026, 11, 27, 19, 16, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        assert ok is True, msg
        db.commit()
        row = db.scalar(select(Customer).where(Customer.id == 474))
        assert row is not None
        assert row.phone
    finally:
        db.close()


def test_pull_cursor_survives_state_refresh(client: TestClient, monkeypatch) -> None:
    """تحديث حالة الاتصال لا يمسح آخر حدث تم سحبه."""
    from infra.config import get_settings
    from infra.db import get_session_factory
    from modules.sync import client as sync_client
    from modules.sync.models import SyncState

    os.environ["ONLINE_SYNC_URL"] = "https://example.test"
    os.environ["SYNC_PULL_ENABLED"] = "true"
    get_settings.cache_clear()

    Session = get_session_factory()
    db = Session()
    try:
        from sqlalchemy import select

        state = db.scalar(select(SyncState).where(SyncState.site_id == "site-test"))
        if state is None:
            state = SyncState(site_id="site-test", last_event_id="old-cursor")
            db.add(state)
        else:
            state.last_event_id = "old-cursor"
        db.commit()

        def fake_post(url, payload, api_key):  # noqa: ARG001
            if payload.get("last_event_id") == "evt-new":
                return {"events": [], "has_more": False}
            return {
                "events": [
                    {
                        "event_id": "evt-new",
                        "site_id": "baytak-central",
                        "action": "INSERT",
                        "table_name": "not_a_table",
                        "record_id": "1",
                        "payload_json": "{}",
                        "source_updated_at": "2026-11-28T12:00:00+00:00",
                    }
                ],
                "has_more": False,
            }

        monkeypatch.setattr(sync_client, "_http_post", fake_post)
        applied, err = sync_client.pull_remote(db)
        assert err is None
        assert applied == 0
        db.expire_all()
        state = db.query(SyncState).filter(SyncState.site_id == "site-test").one()
        assert state.last_event_id == "evt-new"
    finally:
        db.close()


def test_live_meal_binds_to_open_stay_by_room_number(client: TestClient) -> None:
    """وجبة اللايف تظهر على نزيل الشقة حتى لو رقم الحجز البعيد لا يطابق المحلي."""
    import json
    from datetime import date
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.models import HotelRoom, RoomCharge, RoomPhysicalStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event
    from sqlalchemy import select

    Session = get_session_factory()
    db = Session()
    try:
        room = HotelRoom(
            number="202",
            nightly_price=100,
            physical_status=RoomPhysicalStatus.OCCUPIED,
            is_active=True,
        )
        db.add(room)
        db.flush()
        booking = HotelBooking(
            reference="MEAL-ROOM-202",
            room_id=room.id,
            guest_name="نزيل الوجبة",
            booking_status=BookingStatus.CHECKED_IN,
            check_in=date(2026, 11, 27),
            check_out=date(2026, 11, 29),
            paid_amount=Decimal("100.000"),
        )
        db.add(booking)
        db.commit()

        remote = SyncIncomingEvent(
            event_id="meal-by-room-number",
            site_id="baytak-central",
            action="INSERT",
            table_name="hotel_room_charges",
            record_id="None",
            payload_json=json.dumps(
                {
                    "id": None,
                    "sale_id": 99001,
                    "room_id": 99999,
                    "booking_id": 88888,
                    "room_number": "202",
                    "booking_reference": "MEAL-ROOM-202",
                    "guest_amount": "45.000",
                    "company_amount": "0",
                    "service_code": "POS_RESTAURANT",
                    "folio_side": "GUEST",
                    "is_settled": False,
                }
            ),
            source_updated_at=datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        assert ok is True, msg
        db.commit()
        row = db.scalar(select(RoomCharge).where(RoomCharge.room_id == room.id))
        assert row is not None
        assert row.booking_id == booking.id
        assert Decimal(str(row.guest_amount)) == Decimal("45.000")
    finally:
        db.close()


def test_pending_room_charge_is_ahead_of_older_rows(client: TestClient) -> None:
    """وجبة معلّقة تُدفع قبل حدث أقدم من جدول غير عاجل."""
    from infra.db import get_session_factory
    from modules.sync.models import SyncEvent
    from modules.sync.service import get_pending_events

    Session = get_session_factory()
    db = Session()
    try:
        db.add(
            SyncEvent(
                event_id="old-customer",
                site_id="site-test",
                action="UPDATE",
                table_name="customers",
                record_id="1",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc),
            )
        )
        db.add(
            SyncEvent(
                event_id="new-meal",
                site_id="site-test",
                action="INSERT",
                table_name="hotel_room_charges",
                record_id="9",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
            )
        )
        db.commit()
        pending = get_pending_events(db, limit=100)
        ids = [ev.event_id for ev in pending]
        assert ids.index("new-meal") < ids.index("old-customer")
    finally:
        db.close()


def test_pending_debt_is_ahead_of_bookings(client: TestClient) -> None:
    """ذمة جديدة تُدفع قبل حجز أقدم حتى يتطابق رقم الذمم فوراً."""
    from infra.db import get_session_factory
    from modules.sync.models import SyncEvent
    from modules.sync.service import get_pending_events

    Session = get_session_factory()
    db = Session()
    try:
        db.add(
            SyncEvent(
                event_id="older-booking",
                site_id="site-test",
                action="UPDATE",
                table_name="hotel_bookings",
                record_id="1",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc),
            )
        )
        db.add(
            SyncEvent(
                event_id="new-debt",
                site_id="site-test",
                action="UPDATE",
                table_name="hotel_booking_debts",
                record_id="4",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
            )
        )
        db.commit()
        pending = get_pending_events(db, limit=100)
        ids = [ev.event_id for ev in pending]
        assert ids.index("new-debt") < ids.index("older-booking")
    finally:
        db.close()


def test_acked_event_survives_sync_state_refresh(client: TestClient) -> None:
    """تأكيد الإرسال يبقى محفوظاً بعد تحديث حالة الاتصال."""
    from infra.db import get_session_factory
    from sqlalchemy import select

    from modules.sync.models import SyncEvent, SyncEventStatus
    from modules.sync.service import mark_events_sent, update_sync_state

    Session = get_session_factory()
    db = Session()
    try:
        db.add(
            SyncEvent(
                event_id="ack-survive",
                site_id="site-test",
                action="UPDATE",
                table_name="hotel_bookings",
                record_id="1",
                payload_json="{}",
                source_updated_at=datetime.now(timezone.utc),
                status=SyncEventStatus.PENDING.value,
            )
        )
        db.commit()
        mark_events_sent(db, ["ack-survive"], acked=True)
        update_sync_state(db, is_online=True, last_error=None)
        db.commit()
        db.expire_all()
        again = db.scalar(select(SyncEvent).where(SyncEvent.event_id == "ack-survive"))
        assert again is not None
        assert again.status == SyncEventStatus.ACKED.value
    finally:
        db.close()


def test_push_parks_event_that_crashes_the_server(client: TestClient, monkeypatch) -> None:
    """حدث واحد يُسقط السيرفر لا يُعاد إرساله فيحجب بقية الحجوزات."""
    import urllib.error

    from infra.config import get_settings
    from infra.db import get_session_factory
    from sqlalchemy import select

    from modules.sync import client as sync_client
    from modules.sync.models import SyncEvent, SyncEventStatus
    from modules.sync.service import MAX_SYNC_RETRIES

    os.environ["ONLINE_SYNC_URL"] = "https://example.test"
    os.environ["ONLINE_SYNC_API_KEY"] = "sync-key-123"
    get_settings.cache_clear()

    Session = get_session_factory()
    db = Session()
    try:
        good = SyncEvent(
            event_id="good-booking",
            site_id="site-test",
            action="UPDATE",
            table_name="hotel_bookings",
            record_id="2",
            payload_json="{}",
            source_updated_at=datetime.now(timezone.utc),
            status=SyncEventStatus.PENDING.value,
        )
        bad = SyncEvent(
            event_id="bad-charge",
            site_id="site-test",
            action="INSERT",
            table_name="hotel_room_charges",
            record_id="None",
            payload_json="{}",
            source_updated_at=datetime.now(timezone.utc),
            status=SyncEventStatus.PENDING.value,
        )
        db.add(good)
        db.add(bad)
        db.commit()

        def fake_post(url, payload, api_key, timeout=45):  # noqa: ARG001
            events = payload.get("events") or []
            if len(events) > 1 or events[0]["event_id"] == "bad-charge":
                raise urllib.error.HTTPError(
                    url, 500, "Internal Server Error", hdrs=None, fp=None
                )
            return {
                "results": [
                    {"event_id": events[0]["event_id"], "applied": True, "message": "applied"}
                ]
            }

        monkeypatch.setattr(sync_client, "_http_post", fake_post)
        monkeypatch.setattr(sync_client, "get_pending_events", lambda _db, limit=100: [good, bad])
        acked, err = sync_client.push_pending(db)
        assert err is None
        assert acked == 1
        db.expire_all()
        good_row = db.scalar(select(SyncEvent).where(SyncEvent.event_id == "good-booking"))
        bad_row = db.scalar(select(SyncEvent).where(SyncEvent.event_id == "bad-charge"))
        assert good_row.status == SyncEventStatus.ACKED.value
        assert bad_row.status == SyncEventStatus.FAILED.value
        assert bad_row.retries >= MAX_SYNC_RETRIES
    finally:
        db.close()


def test_push_network_outage_fails_fast_without_per_event_retry(
    client: TestClient, monkeypatch
) -> None:
    """انقطاع الإنترنت لا يعيد المحاولة حدثاً بحدث (كان يجمّد المنظومة دقائق)."""
    import urllib.error

    from infra.config import get_settings
    from infra.db import get_session_factory

    from modules.sync import client as sync_client
    from modules.sync.models import SyncEvent, SyncEventStatus

    os.environ["ONLINE_SYNC_URL"] = "https://example.test"
    os.environ["ONLINE_SYNC_API_KEY"] = "sync-key-123"
    get_settings.cache_clear()

    Session = get_session_factory()
    db = Session()
    try:
        pending = [
            SyncEvent(
                event_id=f"ev-{i}",
                site_id="site-test",
                action="INSERT",
                table_name="sales",
                record_id=str(i),
                payload_json="{}",
                source_updated_at=datetime.now(timezone.utc),
                status=SyncEventStatus.PENDING.value,
            )
            for i in range(5)
        ]
        for row in pending:
            db.add(row)
        db.commit()

        calls: list[int] = []

        def fake_post(url, payload, api_key, timeout=8):  # noqa: ARG001
            calls.append(len(payload.get("events") or []))
            raise urllib.error.URLError("Network is unreachable")

        monkeypatch.setattr(sync_client, "_http_post", fake_post)
        monkeypatch.setattr(sync_client, "get_pending_events", lambda _db, limit=100: pending)
        acked, err = sync_client.push_pending(db)
        assert acked == 0
        assert err
        # دفعة واحدة فقط — بدون إعادة لكل حدث على حدة
        assert len(calls) == 1
        assert calls[0] == 5
    finally:
        db.close()


def test_sync_http_default_timeout_is_short() -> None:
    """مهلة المزامنة قصيرة حتى لا يُحتجز اتصال قاعدة البيانات عند انقطاع النت."""
    import inspect

    from modules.sync import client as sync_client

    default = inspect.signature(sync_client._http_post).parameters["timeout"].default
    assert int(default) <= 12


def test_sync_scheduler_offline_backoff_exceeds_http_timeout() -> None:
    """عند الأوفلاين ننتظر أطول من مهلة HTTP حتى لا نستنزف المجمع."""
    from modules.sync import client as sync_client
    from modules.sync import scheduler as sync_scheduler
    import inspect

    http_timeout = int(
        inspect.signature(sync_client._http_post).parameters["timeout"].default
    )
    assert sync_scheduler._OFFLINE_BACKOFF_SECONDS >= http_timeout
    assert sync_scheduler._OFFLINE_BACKOFF_SECONDS >= 15


def test_online_expense_and_purchase_apply_once(client: TestClient) -> None:
    """مصروف ومشتريات الأونلاين تُحفظ محلياً، والمخزون يزيد مرة واحدة."""
    import json
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.catalog.models import Product, ProductKind
    from modules.inventory.service import get_balance
    from modules.payments.models import (
        PaymentMethod,
        PaymentMethodKind,
        Purchase,
        PurchaseKind,
        PurchasePayment,
    )
    from modules.sync.models import SyncEvent, SyncIncomingEvent
    from modules.sync.service import _serialize_record, apply_remote_event, get_pending_events
    from sqlalchemy import select

    Session = get_session_factory()
    db = Session()
    try:
        db.info["_sync_processing"] = True
        wallet = PaymentMethod(
            name_ar=f"خزينة اختبار مشتريات {uuid.uuid4().hex[:6]}",
            kind=PaymentMethodKind.CASH,
            can_pay=True,
            is_active=True,
        )
        product = Product(
            name_ar="صنف مزامنة",
            kind=ProductKind.STOCK_ONLY,
            unit="قطعة",
            is_active=True,
        )
        db.add(wallet)
        db.add(product)
        db.flush()
        wallet_name = wallet.name_ar
        product_id = int(product.id)

        expense = SyncIncomingEvent(
            event_id="online-expense-1",
            site_id="baytak-central",
            action="INSERT",
            table_name="purchases",
            record_id="88001",
            payload_json=json.dumps(
                {
                    "id": 88001,
                    "payment_method_id": 999991,
                    "payment_method_name": wallet_name,
                    "kind": "EXPENSE",
                    "amount": "75.000",
                    "expense_category": "كهرباء",
                    "supplier": "شركة الكهرباء",
                    "note": "فاتورة كهرباء",
                    "business_domain": "hotel",
                    "created_at": "2026-11-29T18:00:00+00:00",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc),
        )
        pay = SyncIncomingEvent(
            event_id="online-expense-pay-1",
            site_id="baytak-central",
            action="INSERT",
            table_name="purchase_payments",
            record_id="88002",
            payload_json=json.dumps(
                {
                    "id": 88002,
                    "purchase_id": 88001,
                    "payment_method_id": 999991,
                    "payment_method_name": wallet_name,
                    "amount": "75.000",
                    "created_at": "2026-11-29T18:00:01+00:00",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 18, 0, 1, tzinfo=timezone.utc),
        )
        purchase = SyncIncomingEvent(
            event_id="online-purchase-1",
            site_id="baytak-central",
            action="INSERT",
            table_name="purchases",
            record_id="88010",
            payload_json=json.dumps(
                {
                    "id": 88010,
                    "payment_method_id": wallet.id,
                    "payment_method_name": wallet_name,
                    "kind": "INVENTORY",
                    "amount": "20.000",
                    "supplier": "مورد",
                    "business_domain": "restaurant",
                    "created_at": "2026-11-29T18:05:00+00:00",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 18, 5, tzinfo=timezone.utc),
        )
        line_body = {
            "id": 88011,
            "purchase_id": 88010,
            "product_id": product_id,
            "line_kind": "PRODUCT",
            "quantity": "4.0000",
            "unit_cost": "5.000",
            "line_total": "20.000",
        }
        line = SyncIncomingEvent(
            event_id="online-purchase-line-1",
            site_id="baytak-central",
            action="INSERT",
            table_name="purchase_lines",
            record_id="88011",
            payload_json=json.dumps(line_body),
            source_updated_at=datetime(2026, 11, 29, 18, 5, 1, tzinfo=timezone.utc),
        )
        again = SyncIncomingEvent(
            event_id="online-purchase-line-1-again",
            site_id="baytak-central",
            action="UPDATE",
            table_name="purchase_lines",
            record_id="88011",
            payload_json=json.dumps(line_body),
            source_updated_at=datetime(2026, 11, 29, 18, 6, tzinfo=timezone.utc),
        )

        for event in (expense, pay, purchase, line, again):
            ok, msg = apply_remote_event(db, event)
            assert ok is True, msg
        db.commit()

        saved = db.get(Purchase, 88001)
        assert saved is not None
        assert str(getattr(saved.kind, "value", saved.kind)) == PurchaseKind.EXPENSE.value
        assert saved.payment_method_id == wallet.id
        paid = db.scalar(select(PurchasePayment).where(PurchasePayment.purchase_id == 88001))
        assert paid is not None
        assert Decimal(str(paid.amount)) == Decimal("75.000")
        assert paid.payment_method_id == wallet.id
        assert get_balance(db, product_id) == Decimal("4.0000")

        blob = json.loads(_serialize_record(saved))
        assert blob["payment_method_name"] == wallet_name

        db.add(
            SyncEvent(
                event_id="pending-purchase",
                site_id="site-test",
                action="INSERT",
                table_name="purchases",
                record_id="1",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc),
            )
        )
        db.add(
            SyncEvent(
                event_id="older-customer-row",
                site_id="site-test",
                action="UPDATE",
                table_name="customers",
                record_id="1",
                payload_json="{}",
                source_updated_at=datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc),
            )
        )
        db.commit()
        ids = [ev.event_id for ev in get_pending_events(db, limit=100)]
        assert ids.index("pending-purchase") < ids.index("older-customer-row")
    finally:
        db.close()


def test_older_shift_close_does_not_overwrite_a_newer_one() -> None:
    """إقفال جلسة أقدم لا يرجع فوق إقفال أحدث، والإقفال الأحدث يُطبَّق."""
    from types import SimpleNamespace

    from modules.sync.service import _incoming_is_stale

    local = SimpleNamespace(
        updated_at=None,
        closed_at=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc),
    )
    older = SimpleNamespace(source_updated_at=datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc))
    newer = SimpleNamespace(source_updated_at=datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc))
    assert _incoming_is_stale(local, older, {}) is True
    assert _incoming_is_stale(local, newer, {}) is False


def test_attendance_price_and_transfer_sync(client: TestClient) -> None:
    """حضور وانصراف، سعر شقة، وتحويل خزينة يصلون من السيرفر الآخر."""
    import json
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.hotel.models import HotelRoom
    from modules.hr.models import Employee, AttendanceRecord
    from modules.payments.models import PaymentMethod, PaymentMethodKind, PaymentTransfer
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import TRACKED_TABLES, apply_remote_event

    assert "hr_attendance" in TRACKED_TABLES
    assert "hotel_rooms" in TRACKED_TABLES
    assert "payment_transfers" in TRACKED_TABLES
    assert "hotel_room_charges" in TRACKED_TABLES
    assert "purchases" in TRACKED_TABLES

    Session = get_session_factory()
    db = Session()
    try:
        db.info["_sync_processing"] = True
        employee = Employee(full_name_ar=f"موظف مزامنة {uuid.uuid4().hex[:4]}")
        room = HotelRoom(number=f"P{uuid.uuid4().hex[:4]}", nightly_price=Decimal("100.000"), is_active=True)
        cash = PaymentMethod(
            name_ar=f"كاش مزامنة {uuid.uuid4().hex[:4]}",
            kind=PaymentMethodKind.CASH,
            can_pay=True,
            is_active=True,
        )
        bank = PaymentMethod(
            name_ar=f"مصرف مزامنة {uuid.uuid4().hex[:4]}",
            kind=PaymentMethodKind.BANK,
            can_pay=True,
            is_active=True,
        )
        db.add_all([employee, room, cash, bank])
        db.commit()

        punch = SyncIncomingEvent(
            event_id="att-in",
            site_id="baytak-central",
            action="INSERT",
            table_name="hr_attendance",
            record_id="77001",
            payload_json=json.dumps(
                {
                    "id": 77001,
                    "employee_id": 999001,
                    "employee_name": employee.full_name_ar,
                    "check_in": "2026-11-29T06:00:00+00:00",
                    "source": "MANAGER",
                    "late_minutes": 0,
                    "early_leave_minutes": 0,
                    "overtime_minutes": 0,
                    "overtime_approval_status": "NONE",
                    "approved_overtime_minutes": 0,
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, punch)
        assert ok is True, msg
        out = SyncIncomingEvent(
            event_id="att-out",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hr_attendance",
            record_id="77001",
            payload_json=json.dumps(
                {
                    "id": 77001,
                    "employee_id": 999001,
                    "employee_name": employee.full_name_ar,
                    "check_in": "2026-11-29T06:00:00+00:00",
                    "check_out": "2026-11-29T14:00:00+00:00",
                    "source": "MANAGER",
                    "late_minutes": 0,
                    "early_leave_minutes": 0,
                    "overtime_minutes": 0,
                    "overtime_approval_status": "NONE",
                    "approved_overtime_minutes": 0,
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, out)
        assert ok is True, msg
        row = db.get(AttendanceRecord, 77001)
        assert row is not None
        assert row.employee_id == employee.id
        assert row.check_out is not None

        price = SyncIncomingEvent(
            event_id="room-price",
            site_id="baytak-central",
            action="UPDATE",
            table_name="hotel_rooms",
            record_id=str(room.id),
            payload_json=json.dumps(
                {
                    "id": room.id,
                    "number": room.number,
                    "nightly_price": "180.000",
                    "is_active": True,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ),
            source_updated_at=datetime.now(timezone.utc),
        )
        ok, msg = apply_remote_event(db, price)
        assert ok is True, msg
        db.refresh(room)
        assert Decimal(str(room.nightly_price)) == Decimal("180.000")

        move = SyncIncomingEvent(
            event_id="xfer-1",
            site_id="baytak-central",
            action="INSERT",
            table_name="payment_transfers",
            record_id="66001",
            payload_json=json.dumps(
                {
                    "id": 66001,
                    "transfer_type": "MANUAL",
                    "from_payment_method_id": 888001,
                    "to_payment_method_id": 888002,
                    "from_method_name": cash.name_ar,
                    "to_method_name": bank.name_ar,
                    "amount": "25.000",
                    "status": "POSTED",
                    "note": "تحويل اختبار",
                    "created_at": "2026-11-29T15:00:00+00:00",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, move)
        assert ok is True, msg
        db.commit()
        saved = db.get(PaymentTransfer, 66001)
        assert saved is not None
        assert saved.from_payment_method_id == cash.id
        assert saved.to_payment_method_id == bank.id
        assert Decimal(str(saved.amount)) == Decimal("25.000")
    finally:
        db.close()


def test_online_sale_reaches_pos_once_and_old_cursor_is_not_replayed(client: TestClient) -> None:
    """طلب الأونلاين الذي يحمل بنوداً يُنشأ مرة واحدة، والمؤشر القديم لا يعيد الطلبات العالقة."""
    from infra.db import get_session_factory
    from modules.sales.models import Sale, SaleLine, SaleSource, SaleStatus
    from modules.sync.models import SyncEvent
    from sqlalchemy import func, select

    product_payload = (
        '{"id": 10, "name_ar": "صنف طلب", "sku": "", "barcode": null, "unit": "قطعة", "kind": "FINAL_SELLABLE", '
        '"sell_price": "20.000", "reorder_level": "0", "is_active": true, "show_in_pos": true, '
        '"direct_purchase_enabled": true, "notes": null, "category_id": null, "sales_warehouse_id": null, '
        '"kitchen_department_id": null, "kitchen_section_id": null, "image_filename": null, '
        '"line_modifier_presets": null, "expiry_tracked": false, "expiry_production_date": null, '
        '"expiry_date": null, "expiry_warn_days": 7, "price_linked_to_bom": false, "bom_markup_pct": null, '
        '"reference_unit_cost": null}'
    )
    headers = {"X-Sync-API-Key": "sync-key-123"}
    created = client.post(
        "/api/sync/push",
        json={
            "events": [
                {
                    "event_id": "p10-order",
                    "site_id": "remote-site",
                    "action": "INSERT",
                    "table_name": "products",
                    "record_id": "10",
                    "payload_json": product_payload,
                    "source_updated_at": datetime.now(timezone.utc).isoformat(),
                }
            ]
        },
        headers=headers,
    )
    assert created.status_code == 200

    sale_payload = (
        '{"id": 501, "status": "COMPLETED", "source": "POS", "total": "20.000", '
        '"lines": [{"product_id": 10, "quantity": "1"}]}'
    )
    body = {
        "events": [
            {
                "event_id": "sale-501-upd",
                "site_id": "remote-site",
                "action": "UPDATE",
                "table_name": "sales",
                "record_id": "501",
                "payload_json": sale_payload,
                "source_updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
    }
    first = client.post("/api/sync/push", json=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["results"][0]["applied"] is True, first.json()

    Session = get_session_factory()
    db = Session()
    try:
        from decimal import Decimal

        from modules.catalog.models import Product

        from modules.sync.models import SyncIncomingEvent
        from modules.sync.service import apply_remote_event

        rows = list(db.scalars(select(Sale).where(Sale.external_order_id == "remote-site:501")).all())
        assert len(rows) == 1
        assert rows[0].source == SaleSource.ONLINE
        assert rows[0].status == SaleStatus.COMPLETED
        assert len(rows[0].lines) == 1

        db.info["_sync_processing"] = True
        repeat = SyncIncomingEvent(
            event_id="sale-501-upd-2",
            site_id="remote-site",
            action="UPDATE",
            table_name="sales",
            record_id="501",
            payload_json=sale_payload,
            source_updated_at=datetime.now(timezone.utc),
        )
        ok, msg = apply_remote_event(db, repeat)
        assert ok is True, msg
        assert "already" in msg
        skipped = SyncIncomingEvent(
            event_id="sale-empty",
            site_id="remote-site",
            action="INSERT",
            table_name="sales",
            record_id="None",
            payload_json='{"id": null, "status": "DRAFT", "lines": []}',
            source_updated_at=datetime.now(timezone.utc),
        )
        ok_skip, msg_skip = apply_remote_event(db, skipped)
        assert ok_skip is True, msg_skip
        db.rollback()
        rows_after = list(
            db.scalars(select(Sale).where(Sale.external_order_id == "remote-site:501")).all()
        )
        assert len(rows_after) == 1
        db.info["_sync_processing"] = False

        product = db.scalar(select(Product).where(Product.name_ar == "صنف طلب"))
        assert product is not None
        local_sale = Sale(status=SaleStatus.DRAFT, total=Decimal("0"), source=SaleSource.POS)
        db.add(local_sale)
        db.flush()
        db.add(
            SaleLine(
                sale_id=local_sale.id,
                product_id=product.id,
                quantity=Decimal("2"),
                unit_price=Decimal("20.000"),
                line_total=Decimal("40.000"),
            )
        )
        db.commit()
        outgoing = list(
            db.scalars(
                select(SyncEvent).where(
                    SyncEvent.table_name == "sales",
                    SyncEvent.record_id == str(local_sale.id),
                    SyncEvent.site_id == "site-test",
                )
            ).all()
        )
        payloads = [ev.payload_json for ev in outgoing]
        assert any('"lines": []' not in payload and "quantity" in payload for payload in payloads), payloads

        high = int(db.scalar(select(func.max(SyncEvent.id))) or 0)
    finally:
        db.close()

    anchor = client.post(
        "/api/sync/pull",
        json={"last_event_id": "t-f7246f1f", "anchor": True, "limit": 10, "site_id": "site-test"},
        headers=headers,
    )
    assert anchor.status_code == 200
    anchor_body = anchor.json()
    assert anchor_body["events"] == []
    assert int(anchor_body["high_water_id"]) >= high

    hidden = client.post(
        "/api/sync/pull",
        json={"last_event_id": "~", "after_id": high, "limit": 20, "site_id": "site-test"},
        headers=headers,
    )
    assert hidden.status_code == 200
    assert hidden.json()["events"] == []


def test_newer_online_price_wins_and_older_one_keeps_local() -> None:
    """سعر الأونلاين الأحدث يُطبَّق، والسعر الأقدم لا يمسح تعديل المحلي."""
    from types import SimpleNamespace

    from modules.sync.service import _incoming_is_stale

    local = SimpleNamespace(
        updated_at=datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc),
        modified_at=None,
        closed_at=None,
    )
    older = SimpleNamespace(source_updated_at=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
    newer = SimpleNamespace(source_updated_at=datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc))
    assert _incoming_is_stale(local, older, {"updated_at": "2026-12-04T12:00:00+00:00"}) is True
    assert _incoming_is_stale(local, newer, {"updated_at": "2026-12-04T16:00:00+00:00"}) is False


def test_legacy_pull_cursor_reaches_new_events_and_skips_a_snapshot() -> None:
    """مؤشر t-… لا يخفي أحداث اليوم، ولقطة الشقق الجماعية لا تُطبَّق."""
    from modules.sync.client import (
        is_time_ordered_event_id,
        legacy_pull_cursor,
        skip_old_catchup_sale,
        snapshot_burst_ids,
    )

    now = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)
    cursor = legacy_pull_cursor("t-f7246f1f", now=now)
    assert is_time_ordered_event_id(cursor)
    assert cursor < "20261204160000000000"
    assert not is_time_ordered_event_id("t-f7246f1f")
    again = legacy_pull_cursor("ts:20261204120000000000-abcd", now=now)
    assert again == "20261204120000000000-abcd"

    rooms = [
        {
            "event_id": f"2026120415000000000{i}-aa",
            "table_name": "hotel_rooms",
            "source_updated_at": "2026-12-04T15:00:00+00:00",
        }
        for i in range(8)
    ]
    one_price = {
        "event_id": "20261204150100000000-bb",
        "table_name": "hotel_rooms",
        "source_updated_at": "2026-12-04T15:01:00+00:00",
    }
    burst = snapshot_burst_ids(rooms + [one_price])
    assert len(burst) == 8
    assert one_price["event_id"] not in burst

    old_sale = {
        "table_name": "sales",
        "source_updated_at": "2026-12-04T10:00:00+00:00",
    }
    fresh_sale = {
        "table_name": "sales",
        "source_updated_at": "2026-12-04T15:50:00+00:00",
    }
    assert skip_old_catchup_sale(old_sale, now=now) is True
    assert skip_old_catchup_sale(fresh_sale, now=now) is False
    old_update = {
        "table_name": "sales",
        "action": "UPDATE",
        "source_updated_at": "2026-12-04T10:00:00+00:00",
    }
    assert skip_old_catchup_sale(old_update, now=now) is False
    checkout = {
        "table_name": "hotel_bookings",
        "source_updated_at": "2026-12-04T10:00:00+00:00",
    }
    assert skip_old_catchup_sale(checkout, now=now) is False


def test_pos_shift_applies_when_remote_user_id_missing(client: TestClient) -> None:
    """إغلاق جلسة من موقع آخر لا يسقط إن كان user_id غير موجود — يُحل بالاسم أو بالمسؤول."""
    import json
    from decimal import Decimal

    from infra.db import get_session_factory
    from modules.authz.models import User
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import _serialize_record, apply_remote_event, queue_event
    from modules.sync.models import SyncEventAction

    _login(client)
    db = get_session_factory()()
    try:
        admin = db.query(User).filter(User.username == "admin").one()
        remote = SyncIncomingEvent(
            event_id=f"pos-shift-{uuid.uuid4().hex[:8]}",
            site_id="baytak-central",
            action="INSERT",
            table_name="pos_shifts",
            record_id="99001",
            payload_json=json.dumps(
                {
                    "id": 99001,
                    "user_id": 999999,
                    "user_username": "admin",
                    "employee_id": None,
                    "status": "CLOSED",
                    "opened_at": "2026-12-10T06:00:00+00:00",
                    "closed_at": "2026-12-10T14:00:00+00:00",
                    "opening_cash": "0.000",
                    "opening_bank": "0.000",
                }
            ),
            source_updated_at=datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, remote)
        assert ok is True, msg
        row = db.get(PosShift, 99001)
        assert row is not None
        assert row.user_id == admin.id
        assert row.status == PosShiftStatus.CLOSED
        assert row.closed_at is not None

        # التسلسل المحلي يضم اسم المستخدم حتى ينجح الدفع للايف
        local = PosShift(
            user_id=admin.id,
            status=PosShiftStatus.OPEN,
            opening_cash=Decimal("0"),
            opening_bank=Decimal("0"),
        )
        db.add(local)
        db.flush()
        payload = json.loads(_serialize_record(local))
        assert payload.get("user_username") == "admin"
        assert queue_event(db, local, SyncEventAction.UPDATE.value) is not None
        db.commit()
    finally:
        db.close()


def test_burst_room_price_still_applied(client: TestClient) -> None:
    """لقطة شقق جماعية لا تمسح المحلي، لكن سعر الليلة من نفس الدفعة يُطبَّق."""
    import json
    from decimal import Decimal
    from unittest.mock import patch

    from infra.db import get_session_factory
    from modules.hotel.models import HotelRoom
    from modules.sync import client as sync_client

    _login(client)
    db = get_session_factory()()
    try:
        room = HotelRoom(
            number=f"B{uuid.uuid4().hex[:4]}",
            nightly_price=Decimal("100.000"),
            is_active=True,
        )
        db.add(room)
        db.commit()
        db.refresh(room)

        stamp = "2026-12-04T15:00:00+00:00"
        events = [
            {
                "event_id": f"2026120415000000000{i}-aa",
                "site_id": "baytak-central",
                "action": "UPDATE",
                "table_name": "hotel_rooms",
                "record_id": str(9000 + i),
                "payload_json": json.dumps(
                    {
                        "id": 9000 + i,
                        "number": room.number if i == 0 else f"X{i}",
                        "nightly_price": "250.000" if i == 0 else "10.000",
                        "is_active": True,
                        "updated_at": stamp,
                    }
                ),
                "source_updated_at": stamp,
            }
            for i in range(8)
        ]

        def fake_post(url, payload, api_key, timeout=45):
            if url.endswith("/api/sync/pull"):
                return {"events": events, "has_more": False, "next_cursor_id": 1}
            return {"events": [], "has_more": False}

        with patch.object(sync_client, "_http_post", side_effect=fake_post):
            with patch.object(sync_client, "_base_url", return_value="https://example.test"):
                applied, err = sync_client.pull_remote(db)
        assert err is None, err
        assert applied >= 1
        db.refresh(room)
        assert Decimal(str(room.nightly_price)) == Decimal("250.000")
    finally:
        db.close()

"""أداء: لوحة التحكم ونقطة البيع وتكلفة FIFO بلا استعلام لكل صف."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest

_DB_NAME = f"./tests/test_perf_smooth_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["RUN_BACKGROUND_JOBS"] = "false"
os.environ["SYNC_ENABLED"] = "false"

from app.main import create_app  # noqa: E402
from app.perf_middleware import (  # noqa: E402
    enable_sql_query_counting,
    get_sql_query_count,
    install_sqlalchemy_query_counter,
)
from infra.config import get_settings  # noqa: E402
from infra.db import get_engine, get_session_factory, reset_engine  # noqa: E402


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
def client():
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
    _fresh_db()
    app = create_app()
    install_sqlalchemy_query_counter(get_engine())
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c
    try:
        reset_engine()
    finally:
        _fresh_db()


def _login(client) -> None:
    r = client.post(
        "/auth/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)


def _seed_lots(n: int = 40) -> None:
    from modules.catalog.models import Product, ProductKind
    from modules.inventory.models import InventoryLot, Warehouse
    from modules.payments.models import PaymentMethod, Purchase, PurchaseKind, PurchaseLine
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        warehouse = db.scalar(select(Warehouse).limit(1))
        if warehouse is None:
            warehouse = Warehouse(name_ar="رئيسي", is_main=True, is_active=True)
            db.add(warehouse)
            db.flush()
        pm = db.scalar(select(PaymentMethod).limit(1))
        assert pm is not None
        purchase = Purchase(
            payment_method_id=int(pm.id),
            kind=PurchaseKind.INVENTORY,
            amount=Decimal("0"),
            warehouse_id=int(warehouse.id),
        )
        db.add(purchase)
        db.flush()
        for i in range(n):
            product = Product(
                name_ar=f"مكوّن-{i}-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.STOCK_ONLY,
                is_active=True,
            )
            db.add(product)
            db.flush()
            line = PurchaseLine(
                purchase_id=int(purchase.id),
                product_id=int(product.id),
                quantity=Decimal("5"),
                unit_cost=Decimal("2.500"),
                line_total=Decimal("12.500"),
            )
            db.add(line)
            db.flush()
            db.add(
                InventoryLot(
                    lot_code=f"T{purchase.id}-{i}-{uuid.uuid4().hex[:6]}",
                    purchase_id=int(purchase.id),
                    purchase_line_id=int(line.id),
                    product_id=int(product.id),
                    warehouse_id=int(warehouse.id),
                    qty_received=Decimal("5"),
                    qty_remaining=Decimal("5") if i % 7 else Decimal("0"),
                    unit_cost=Decimal("2.500") + Decimal(i) / Decimal("100"),
                )
            )
            if i % 7:
                line2 = PurchaseLine(
                    purchase_id=int(purchase.id),
                    product_id=int(product.id),
                    quantity=Decimal("3"),
                    unit_cost=Decimal("9.000"),
                    line_total=Decimal("27.000"),
                )
                db.add(line2)
                db.flush()
                db.add(
                    InventoryLot(
                        lot_code=f"T{purchase.id}-b-{i}-{uuid.uuid4().hex[:6]}",
                        purchase_id=int(purchase.id),
                        purchase_line_id=int(line2.id),
                        product_id=int(product.id),
                        warehouse_id=int(warehouse.id),
                        qty_received=Decimal("3"),
                        qty_remaining=Decimal("3"),
                        unit_cost=Decimal("9.000"),
                    )
                )
        db.commit()


def _open_admin_shift() -> None:
    from modules.authz.models import User
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        existing = db.scalar(
            select(PosShift).where(
                PosShift.user_id == admin.id,
                PosShift.status == PosShiftStatus.OPEN,
            )
        )
        if existing is None:
            db.add(
                PosShift(
                    user_id=int(admin.id),
                    status=PosShiftStatus.OPEN,
                    opening_cash=Decimal("0"),
                    opened_at=datetime.now(timezone.utc),
                )
            )
        db.commit()


def test_fifo_unit_cost_map_is_batched_and_uses_oldest_remaining_lot(client):
    from modules.inventory.costing import fifo_unit_cost_map
    from modules.inventory.lots import fifo_next_unit_cost
    from modules.inventory.models import InventoryLot
    from sqlalchemy import select

    _seed_lots(40)
    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        costs = fifo_unit_cost_map(db)
        qcount = get_sql_query_count()
        assert qcount <= 3, f"FIFO map SQL too high: {qcount}"
        product_ids = list(
            db.scalars(select(InventoryLot.product_id).distinct()).all()
        )
        checked = 0
        for pid in product_ids:
            expected = fifo_next_unit_cost(db, int(pid))
            if expected is None:
                assert int(pid) not in costs
            else:
                assert costs[int(pid)] == expected
                checked += 1
        assert checked >= 30


def test_shift_expense_ui_context_query_count_bounded(client):
    from modules.pos_shifts.shift_expenses import shift_expense_ui_context

    _open_admin_shift()
    Session = get_session_factory()
    with Session() as db:
        from modules.pos_shifts.models import PosShift, PosShiftStatus
        from sqlalchemy import select

        shift = db.scalar(select(PosShift).where(PosShift.status == PosShiftStatus.OPEN))
        assert shift is not None
        enable_sql_query_counting()
        ctx = shift_expense_ui_context(db, int(shift.id))
        qcount = get_sql_query_count()
        assert ctx["shift_expense_categories"]
        assert "advance" in ctx["shift_expense_advance_keys"] or any(
            "سلف" in lab for _k, lab in ctx["shift_expense_categories"]
        )
        assert qcount <= 30, f"shift expense UI SQL too high: {qcount}"


def test_pos_page_query_count_bounded(client):
    _login(client)
    _open_admin_shift()
    r = client.get("/pos", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    assert qcount <= 140, f"/pos SQL too high: {qcount}"


def test_dashboard_query_count_bounded_with_many_lots(client):
    _seed_lots(40)
    _login(client)
    r = client.get("/", follow_redirects=True)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    assert qcount <= 280, f"dashboard SQL too high: {qcount}"


def test_sync_insert_event_gets_real_record_id(client):
    from modules.catalog.models import Product, ProductKind
    from modules.sync.models import SyncEvent
    from sqlalchemy import select

    os.environ["SYNC_ENABLED"] = "true"
    get_settings.cache_clear()
    Session = get_session_factory()
    with Session() as db:
        product = Product(
            name_ar=f"مزامنة-{uuid.uuid4().hex[:5]}",
            unit="قطعة",
            kind=ProductKind.STOCK_ONLY,
            is_active=True,
        )
        db.add(product)
        db.commit()
        pid = int(product.id)
        events = list(
            db.scalars(
                select(SyncEvent)
                .where(SyncEvent.table_name == "products")
                .order_by(SyncEvent.id.desc())
            ).all()
        )
        ev = next((row for row in events if str(row.record_id) == str(pid)), None)
        assert ev is not None, [
            (row.record_id, row.action, (row.payload_json or "")[:80]) for row in events[:8]
        ]
        assert ev.record_id not in (None, "", "None")
        assert f'"id": {pid}' in (ev.payload_json or "")
    os.environ["SYNC_ENABLED"] = "false"
    get_settings.cache_clear()


def test_apply_invoice_item_without_invoice_is_skipped(client):
    from modules.hotel.booking_models import HotelInvoiceItem
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_generic_event
    from sqlalchemy import func, select

    Session = get_session_factory()
    with Session() as db:
        before = int(db.scalar(select(func.count()).select_from(HotelInvoiceItem)) or 0)
        ev = SyncIncomingEvent(
            event_id=f"test-{uuid.uuid4().hex}",
            site_id="remote-site",
            action="INSERT",
            table_name="hotel_invoice_items",
            record_id="999001",
            payload_json=(
                '{"id": 999001, "invoice_id": 999001, "description": "إقامة 2 ليلة",'
                ' "quantity": "1", "unit_price": "780.000", "line_total": "780.000",'
                ' "item_type": "accommodation"}'
            ),
            source_updated_at=datetime.now(timezone.utc),
        )
        db.add(ev)
        db.flush()
        ok, msg = apply_generic_event(db, ev)
        db.commit()
        after = int(db.scalar(select(func.count()).select_from(HotelInvoiceItem)) or 0)
        assert after == before
        assert ok is False
        assert "missing" in (msg or "").lower() or "skip" in (msg or "").lower()

        from datetime import date, timedelta

        from modules.hotel.booking_models import (
            BookingPaymentStatus,
            BookingStatus,
            GuestType,
            HotelBooking,
            HotelInvoice,
            HotelInvoiceStatus,
            RecordKind,
        )

        booking = HotelBooking(
            reference=f"INV-{uuid.uuid4().hex[:8]}",
            record_kind=RecordKind.BOOKING,
            guest_type=GuestType.INDIVIDUAL,
            guest_name="نزيل فاتورة",
            check_in=date.today(),
            check_out=date.today() + timedelta(days=1),
            adults=1,
            children=0,
            accommodation_total=Decimal("780.000"),
            discount_amount=Decimal("0"),
            paid_amount=Decimal("0"),
            booking_status=BookingStatus.CHECKED_OUT,
            payment_status=BookingPaymentStatus.UNPAID,
            property_id=1,
        )
        db.add(booking)
        db.flush()
        db.add(
            HotelInvoice(
                id=999001,
                booking_id=int(booking.id),
                invoice_number=f"HI-{uuid.uuid4().hex[:6]}",
                status=HotelInvoiceStatus.ISSUED,
                total=Decimal("780.000"),
            )
        )
        db.commit()
        ok2, msg2 = apply_generic_event(db, ev)
        db.commit()
        after_retry = int(
            db.scalar(select(func.count()).select_from(HotelInvoiceItem)) or 0
        )
        assert ok2 is True, msg2
        assert after_retry == before + 1


def test_cogs_summary_does_not_query_each_sold_product(client):
    from datetime import timedelta

    from modules.catalog.models import Product, ProductKind
    from modules.reporting.queries import cogs_summary
    from modules.sales.models import Sale, SaleLine, SaleStatus
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        products = []
        for i in range(36):
            p = Product(
                name_ar=f"مباع-{i}-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.FINAL_SELLABLE,
                sell_price=Decimal("10"),
                reference_unit_cost=Decimal("3.250"),
                is_active=True,
            )
            db.add(p)
            products.append(p)
        db.flush()
        sale = Sale(status=SaleStatus.COMPLETED, total=Decimal("360"))
        db.add(sale)
        db.flush()
        for p in products:
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(p.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("10"),
                    line_total=Decimal("10"),
                )
            )
        db.commit()

    now = datetime.now(timezone.utc)
    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        total = cogs_summary(db, now - timedelta(days=1), now + timedelta(days=1))
        qcount = get_sql_query_count()
        assert total > 0
        assert qcount <= 20, f"COGS SQL too high: {qcount}"


def test_payables_summary_query_count_bounded(client):
    from modules.payables.service import payables_summary
    from modules.payments.models import PaymentMethod, Purchase, PurchaseKind, PurchasePayment
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        pm = db.scalar(select(PaymentMethod).limit(1))
        assert pm is not None
        for i in range(24):
            purchase = Purchase(
                payment_method_id=int(pm.id),
                kind=PurchaseKind.INVENTORY,
                supplier=f"مورد-{i}",
                amount=Decimal("100.000"),
            )
            db.add(purchase)
            db.flush()
            db.add(
                PurchasePayment(
                    purchase_id=int(purchase.id),
                    payment_method_id=int(pm.id),
                    amount=Decimal("40.000"),
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        summary = payables_summary(db)
        qcount = get_sql_query_count()
        assert summary.invoice_count_with_balance >= 24
        assert qcount <= 8, f"payables SQL too high: {qcount}"


def test_follow_ups_due_count_query_count_bounded(client):
    from datetime import date, timedelta

    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        BookingStatus,
        GuestType,
        HotelBooking,
        HotelRoomType,
        RecordKind,
    )
    from modules.hotel.follow_up import follow_ups_due_count
    from modules.hotel.models import HotelRoom

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع متابعة", base_price=Decimal("80"), is_active=True)
        db.add(rt)
        db.flush()
        today = date.today()
        for i in range(18):
            room = HotelRoom(
                number=f"F-{i}-{uuid.uuid4().hex[:3]}",
                room_type_id=rt.id,
                property_id=1,
                is_active=True,
            )
            db.add(room)
            db.flush()
            db.add(
                HotelBooking(
                    reference=f"FU-{uuid.uuid4().hex[:8]}",
                    record_kind=RecordKind.BOOKING,
                    guest_type=GuestType.INDIVIDUAL,
                    guest_name=f"نزيل {i}",
                    room_id=room.id,
                    room_type_id=rt.id,
                    check_in=today - timedelta(days=1),
                    check_out=today + timedelta(days=3),
                    adults=1,
                    children=0,
                    accommodation_total=Decimal("160.000"),
                    discount_amount=Decimal("0"),
                    paid_amount=Decimal("0"),
                    booking_status=BookingStatus.CHECKED_IN,
                    payment_status=BookingPaymentStatus.UNPAID,
                    property_id=1,
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        n = follow_ups_due_count(db)
        qcount = get_sql_query_count()
        assert n >= 0
        assert qcount <= 8, f"follow-up SQL too high: {qcount}"


def test_booking_pay_summaries_do_not_defer_load_each_service(client):
    from datetime import date, timedelta

    from modules.hotel.booking_debts import bookings_list_pay_summaries
    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        BookingStatus,
        GuestType,
        HotelBooking,
        HotelBookingService,
        HotelRoomType,
        RecordKind,
    )
    from modules.hotel.models import HotelRoom

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع فوليو", base_price=Decimal("90"), is_active=True)
        db.add(rt)
        db.flush()
        room = HotelRoom(
            number=f"P-{uuid.uuid4().hex[:4]}",
            room_type_id=rt.id,
            property_id=1,
            is_active=True,
        )
        db.add(room)
        db.flush()
        today = date.today()
        booking = HotelBooking(
            reference=f"PS-{uuid.uuid4().hex[:8]}",
            record_kind=RecordKind.BOOKING,
            guest_type=GuestType.INDIVIDUAL,
            guest_name="نزيل فوليو",
            room_id=room.id,
            room_type_id=rt.id,
            check_in=today,
            check_out=today + timedelta(days=1),
            adults=1,
            children=0,
            accommodation_total=Decimal("90.000"),
            discount_amount=Decimal("0"),
            paid_amount=Decimal("0"),
            booking_status=BookingStatus.CHECKED_IN,
            payment_status=BookingPaymentStatus.UNPAID,
            property_id=1,
        )
        db.add(booking)
        db.flush()
        bid = int(booking.id)
        for i in range(16):
            db.add(
                HotelBookingService(
                    booking_id=bid,
                    name_ar=f"خدمة {i}",
                    quantity=Decimal("1"),
                    unit_price=Decimal("5"),
                    line_total=Decimal("5"),
                    charged_to_guest=True,
                    folio_side="GUEST",
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        rows = bookings_list_pay_summaries(db, [bid])
        qcount = get_sql_query_count()
        assert bid in rows
        assert qcount <= 20, f"pay summaries SQL too high: {qcount}"


def test_kds_list_tickets_batches_first_ticket_lookup(client):
    from modules.catalog.models import Product, ProductKind
    from modules.kds.service import list_tickets
    from modules.sales.models import KitchenTicket, Sale, SaleLine, SaleStatus, TicketStatus

    Session = get_session_factory()
    with Session() as db:
        product = Product(
            name_ar=f"طبق-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("12"),
            is_active=True,
            show_in_pos=True,
        )
        db.add(product)
        db.flush()
        for i in range(12):
            sale = Sale(status=SaleStatus.COMPLETED, total=Decimal("12"))
            db.add(sale)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("12"),
                    line_total=Decimal("12"),
                )
            )
            db.add(
                KitchenTicket(
                    sale_id=int(sale.id),
                    status=TicketStatus.PENDING,
                    is_supplement=False,
                )
            )
            db.add(
                KitchenTicket(
                    sale_id=int(sale.id),
                    status=TicketStatus.PENDING,
                    is_supplement=False,
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        tickets = list_tickets(db, only_open=True, limit=80)
        qcount = get_sql_query_count()
        assert len(tickets) >= 12
        assert qcount <= 25, f"KDS list SQL too high: {qcount}"


def test_fixed_assets_summary_does_not_load_each_purchase(client):
    from modules.payments.depreciation import fixed_assets_summary
    from modules.payments.models import PaymentMethod, Purchase, PurchaseKind, PurchaseLine
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        pm = db.scalar(select(PaymentMethod).limit(1))
        assert pm is not None
        for i in range(18):
            purchase = Purchase(
                payment_method_id=int(pm.id),
                kind=PurchaseKind.ASSET,
                supplier=f"أصل-{i}",
                amount=Decimal("1200.000"),
            )
            db.add(purchase)
            db.flush()
            db.add(
                PurchaseLine(
                    purchase_id=int(purchase.id),
                    product_id=None,
                    item_name=f"جهاز {i}",
                    quantity=Decimal("1"),
                    unit_cost=Decimal("1200"),
                    line_total=Decimal("1200"),
                    useful_life_months=36,
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        summary = fixed_assets_summary(db)
        qcount = get_sql_query_count()
        assert summary.asset_count >= 18
        assert qcount <= 8, f"fixed assets SQL too high: {qcount}"


def test_badge_counts_does_not_reload_each_purchase(client):
    from modules.authz.models import User
    from modules.dashboard_notify.constants import PURCHASES
    from modules.dashboard_notify.models import DashboardActivity
    from modules.dashboard_notify.service import badge_counts
    from modules.payments.models import PaymentMethod, Purchase, PurchaseKind
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        pm = db.scalar(select(PaymentMethod).limit(1))
        assert admin is not None and pm is not None
        for i in range(20):
            purchase = Purchase(
                payment_method_id=int(pm.id),
                kind=PurchaseKind.INVENTORY,
                supplier=f"شارة-{i}",
                amount=Decimal("50.000"),
            )
            db.add(purchase)
            db.flush()
            db.add(
                DashboardActivity(
                    section_key=PURCHASES,
                    event_type="change",
                    ref_id=int(purchase.id),
                    note=f"شراء {i}",
                )
            )
        db.commit()
        admin_id = int(admin.id)

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        counts = badge_counts(db, admin_id)
        qcount = get_sql_query_count()
        assert counts.get(PURCHASES, 0) >= 20
        assert qcount <= 30, f"badge SQL too high: {qcount}"


def test_missing_public_upload_does_not_query_db(client):
    r = client.get("/uploads/products/missing-perf-image.png")
    assert r.status_code == 404
    assert "x-db-query-count" in r.headers
    qcount = int(r.headers.get("x-db-query-count") or 0)
    assert qcount == 0, f"missing upload SQL too high: {qcount}"


def test_product_image_url_skips_missing_file(client):
    from app.jinja_env import _product_image_url

    assert _product_image_url("missing-perf-image.png") is None


def test_remote_attendance_checkout_still_applies(client):
    import json

    from modules.hr.models import AttendanceRecord, Employee
    from modules.sync.models import SyncIncomingEvent
    from modules.sync.service import apply_remote_event

    Session = get_session_factory()
    with Session() as db:
        employee = Employee(full_name_ar=f"حضور-{uuid.uuid4().hex[:4]}")
        db.add(employee)
        db.commit()
        emp_id = int(employee.id)
        name = employee.full_name_ar

        punch = SyncIncomingEvent(
            event_id=f"att-in-{uuid.uuid4().hex[:8]}",
            site_id="remote-site",
            action="INSERT",
            table_name="hr_attendance",
            record_id="88001",
            payload_json=json.dumps(
                {
                    "id": 88001,
                    "employee_id": emp_id,
                    "employee_name": name,
                    "check_in": "2026-11-29T06:00:00+00:00",
                    "source": "MANAGER",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, punch)
        assert ok is True, msg
        out = SyncIncomingEvent(
            event_id=f"att-out-{uuid.uuid4().hex[:8]}",
            site_id="remote-site",
            action="UPDATE",
            table_name="hr_attendance",
            record_id="88001",
            payload_json=json.dumps(
                {
                    "id": 88001,
                    "employee_id": emp_id,
                    "employee_name": name,
                    "check_in": "2026-11-29T06:00:00+00:00",
                    "check_out": "2026-11-29T14:00:00+00:00",
                    "source": "MANAGER",
                }
            ),
            source_updated_at=datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc),
        )
        ok, msg = apply_remote_event(db, out)
        assert ok is True, msg
        db.commit()
        row = db.get(AttendanceRecord, 88001)
        assert row is not None
        assert row.check_out is not None


def test_open_debts_summary_does_not_cascade_each_booking(client):
    from datetime import date, timedelta

    from modules.hotel.booking_debts import open_debts_summary
    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        BookingStatus,
        GuestType,
        HotelBooking,
        HotelBookingDebt,
        HotelBookingDebtStatus,
        HotelBookingGuest,
        HotelRoomType,
        RecordKind,
    )
    from modules.hotel.models import HotelRoom

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع ذمم", base_price=Decimal("70"), is_active=True)
        db.add(rt)
        db.flush()
        today = date.today()
        for i in range(16):
            room = HotelRoom(
                number=f"D-{i}-{uuid.uuid4().hex[:3]}",
                room_type_id=rt.id,
                property_id=1,
                is_active=True,
            )
            db.add(room)
            db.flush()
            booking = HotelBooking(
                reference=f"DBT-{uuid.uuid4().hex[:8]}",
                record_kind=RecordKind.BOOKING,
                guest_type=GuestType.INDIVIDUAL,
                guest_name=f"مدين {i}",
                room_id=room.id,
                room_type_id=rt.id,
                check_in=today - timedelta(days=2),
                check_out=today - timedelta(days=1),
                adults=1,
                children=0,
                accommodation_total=Decimal("70.000"),
                discount_amount=Decimal("0"),
                paid_amount=Decimal("0"),
                booking_status=BookingStatus.CHECKED_OUT,
                payment_status=BookingPaymentStatus.UNPAID,
                property_id=1,
            )
            db.add(booking)
            db.flush()
            db.add(
                HotelBookingGuest(
                    booking_id=int(booking.id),
                    full_name=f"مدين {i}",
                    is_primary=True,
                )
            )
            db.add(
                HotelBookingDebt(
                    booking_id=int(booking.id),
                    amount=Decimal("70.000"),
                    amount_remaining=Decimal("70.000"),
                    status=HotelBookingDebtStatus.OPEN,
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        rows, total = open_debts_summary(db)
        qcount = get_sql_query_count()
        assert len(rows) >= 16
        assert total >= Decimal("1000")
        assert qcount <= 8, f"open debts SQL too high: {qcount}"


def test_build_folio_batches_room_charge_outstanding(client):
    from datetime import date, timedelta

    from modules.catalog.models import Product, ProductKind
    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        BookingStatus,
        GuestType,
        HotelBooking,
        HotelRoomType,
        RecordKind,
    )
    from modules.hotel.folio import build_folio
    from modules.hotel.models import HotelRoom, RoomCharge
    from modules.sales.models import Sale, SaleLine, SaleStatus

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع فوليو شحن", base_price=Decimal("90"), is_active=True)
        db.add(rt)
        db.flush()
        room = HotelRoom(
            number=f"FC-{uuid.uuid4().hex[:4]}",
            room_type_id=rt.id,
            property_id=1,
            is_active=True,
        )
        db.add(room)
        db.flush()
        today = date.today()
        booking = HotelBooking(
            reference=f"FC-{uuid.uuid4().hex[:8]}",
            record_kind=RecordKind.BOOKING,
            guest_type=GuestType.INDIVIDUAL,
            guest_name="نزيل فوليو شحن",
            room_id=room.id,
            room_type_id=rt.id,
            check_in=today,
            check_out=today + timedelta(days=1),
            adults=1,
            children=0,
            accommodation_total=Decimal("90.000"),
            discount_amount=Decimal("0"),
            paid_amount=Decimal("0"),
            booking_status=BookingStatus.CHECKED_IN,
            payment_status=BookingPaymentStatus.UNPAID,
            property_id=1,
        )
        db.add(booking)
        db.flush()
        product = Product(
            name_ar="وجبة فوليو",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            is_active=True,
            sell_price=Decimal("12"),
        )
        db.add(product)
        db.flush()
        bid = int(booking.id)
        for _ in range(12):
            sale = Sale(
                status=SaleStatus.COMPLETED,
                total=Decimal("12"),
                booking_id=bid,
                room_id=int(room.id),
            )
            db.add(sale)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("12"),
                    line_total=Decimal("12"),
                )
            )
            db.add(
                RoomCharge(
                    sale_id=int(sale.id),
                    room_id=int(room.id),
                    booking_id=bid,
                    is_settled=False,
                )
            )
        db.commit()

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        folio = build_folio(db, bid)
        qcount = get_sql_query_count()
        assert folio is not None
        assert qcount <= 40, f"folio SQL too high: {qcount}"


def _capture_sql(engine):
    from sqlalchemy import event

    statements: list[str] = []

    def _after(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        statements.append(str(statement))

    event.listen(engine, "after_cursor_execute", _after)
    return statements, _after


def test_receivables_summary_does_not_load_sale_lines(client):
    from modules.catalog.models import Product, ProductKind
    from modules.receivables.service import receivables_summary
    from modules.sales.models import Sale, SaleLine, SaleStatus

    Session = get_session_factory()
    with Session() as db:
        product = Product(
            name_ar=f"ذمم-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("10"),
            is_active=True,
        )
        db.add(product)
        db.flush()
        for _ in range(24):
            sale = Sale(status=SaleStatus.COMPLETED, total=Decimal("10.000"))
            db.add(sale)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("10"),
                    line_total=Decimal("10"),
                )
            )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            enable_sql_query_counting()
            summary = receivables_summary(db)
            qcount = get_sql_query_count()
            from modules.receivables.service import build_receivable_rows

            rows = build_receivable_rows(db)
            row_total = sum((r.outstanding for r in rows), Decimal("0")).quantize(
                Decimal("0.001")
            )
            row_with_bal = sum(1 for r in rows if r.outstanding > 0)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    assert summary.invoice_count_with_balance >= 24
    assert summary.total_outstanding >= Decimal("240")
    assert summary.total_outstanding == row_total
    assert summary.invoice_count_with_balance == row_with_bal
    orm_line_loads = [
        s for s in statements if "sale_lines.id" in s.lower() and "from sale_lines" in s.lower()
    ]
    assert not orm_line_loads, f"receivables loaded sale lines: {orm_line_loads[:2]}"
    table_loads = [s for s in statements if "dining_tables" in s.lower()]
    assert not table_loads, f"receivables summary loaded tables: {table_loads[:1]}"
    assert qcount <= 16, f"receivables SQL too high: {qcount}"


def test_open_debts_summary_does_not_load_booking_collections(client):
    from datetime import date, timedelta

    from modules.hotel.booking_debts import open_debts_summary
    from modules.hotel.booking_models import (
        BookingPaymentStatus,
        BookingStatus,
        GuestType,
        HotelBooking,
        HotelBookingDebt,
        HotelBookingDebtStatus,
        HotelBookingGuest,
        HotelBookingService,
        HotelRoomType,
        RecordKind,
    )
    from modules.hotel.models import HotelRoom

    Session = get_session_factory()
    with Session() as db:
        rt = HotelRoomType(name_ar="نوع ذمم", base_price=Decimal("80"), is_active=True)
        db.add(rt)
        db.flush()
        today = date.today()
        for i in range(12):
            room = HotelRoom(
                number=f"D-{i}-{uuid.uuid4().hex[:3]}",
                room_type_id=rt.id,
                property_id=1,
                is_active=True,
            )
            db.add(room)
            db.flush()
            booking = HotelBooking(
                reference=f"DBT-{uuid.uuid4().hex[:8]}",
                record_kind=RecordKind.BOOKING,
                guest_type=GuestType.INDIVIDUAL,
                guest_name=f"نزيل {i}",
                room_id=room.id,
                room_type_id=rt.id,
                check_in=today,
                check_out=today + timedelta(days=1),
                adults=1,
                children=0,
                accommodation_total=Decimal("80.000"),
                discount_amount=Decimal("0"),
                paid_amount=Decimal("0"),
                booking_status=BookingStatus.CHECKED_OUT,
                payment_status=BookingPaymentStatus.UNPAID,
                property_id=1,
            )
            db.add(booking)
            db.flush()
            db.add(
                HotelBookingGuest(
                    booking_id=int(booking.id),
                    full_name=f"نزيل {i}",
                )
            )
            db.add(
                HotelBookingService(
                    booking_id=int(booking.id),
                    name_ar="خدمة",
                    quantity=Decimal("1"),
                    unit_price=Decimal("5"),
                    line_total=Decimal("5"),
                    charged_to_guest=True,
                    folio_side="GUEST",
                )
            )
            db.add(
                HotelBookingDebt(
                    booking_id=int(booking.id),
                    amount=Decimal("80.000"),
                    amount_remaining=Decimal("80.000"),
                    status=HotelBookingDebtStatus.OPEN,
                )
            )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            enable_sql_query_counting()
            rows, total = open_debts_summary(db)
            qcount = get_sql_query_count()
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    assert len(rows) >= 12
    assert total >= Decimal("960")
    heavy = [
        s
        for s in statements
        if any(
            token in s.lower()
            for token in (
                "hotel_booking_guests",
                "hotel_booking_services",
                "hotel_booking_payments",
                "hotel_room_media",
            )
        )
    ]
    assert not heavy, f"hotel debts loaded booking collections: {heavy[:3]}"
    assert qcount <= 6, f"hotel debts SQL too high: {qcount}"


def test_payment_methods_cache_survives_unrelated_flush(client):
    from modules.catalog.models import Product, ProductKind
    from modules.inventory.costing import fifo_unit_cost_map  # noqa: F401  registers flush cache hooks
    from modules.payments.service import list_payment_methods

    Session = get_session_factory()
    with Session() as db:
        enable_sql_query_counting()
        first = list_payment_methods(db, only_active=True)
        assert first
        db.add(
            Product(
                name_ar=f"كاش-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.STOCK_ONLY,
                is_active=True,
            )
        )
        db.flush()
        after_flush = get_sql_query_count()
        second = list_payment_methods(db, only_active=True)
        qcount = get_sql_query_count()
        assert len(second) == len(first)
        assert qcount == after_flush, (
            f"payment methods re-queried after unrelated flush: {after_flush} -> {qcount}"
        )


def test_low_stock_by_warehouse_batches_products_and_movements(client):
    from modules.catalog.models import Product, ProductKind
    from modules.inventory.models import StockMovement, StockMovementType, Warehouse
    from modules.inventory.service import low_stock_by_warehouse
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        warehouses = list(db.scalars(select(Warehouse).where(Warehouse.is_active.is_(True))).all())
        if len(warehouses) < 2:
            db.add(Warehouse(name_ar="فرع أداء", is_main=False, is_active=True))
            db.flush()
            warehouses = list(
                db.scalars(select(Warehouse).where(Warehouse.is_active.is_(True))).all()
            )
        for i in range(30):
            product = Product(
                name_ar=f"نقص-{i}-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.STOCK_ONLY,
                reorder_level=Decimal("5"),
                is_active=True,
            )
            db.add(product)
            db.flush()
            db.add(
                StockMovement(
                    product_id=int(product.id),
                    warehouse_id=int(warehouses[0].id),
                    quantity=Decimal("1"),
                    movement_type=StockMovementType.ADJUSTMENT,
                )
            )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            enable_sql_query_counting()
            rows = low_stock_by_warehouse(db)
            qcount = get_sql_query_count()
            low_n = sum(len(items) for _wh, items in rows)
            expected = {
                (int(wh.id), int(p.id), Decimal(str(qty)))
                for wh, items in rows
                for p, qty in items
            }
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    from modules.inventory.service import list_warehouses, low_stock_products

    Session = get_session_factory()
    with Session() as db:
        baseline = {
            (int(wh.id), int(p.id), Decimal(str(qty)))
            for wh in list_warehouses(db, active_only=True)
            for p, qty in low_stock_products(db, int(wh.id))
        }
    product_loads = [
        s
        for s in statements
        if "from products" in s.lower()
        and "products.kind" in s.lower()
        and "stock_movements" not in s.lower()
    ]
    movement_groups = [
        s
        for s in statements
        if "from stock_movements" in s.lower() and "group by" in s.lower()
    ]
    assert low_n >= 30
    assert expected == baseline
    assert len(product_loads) <= 1, f"low stock reloaded products per warehouse: {len(product_loads)}"
    assert len(movement_groups) <= 1, f"low stock regrouped movements per warehouse: {len(movement_groups)}"
    assert qcount <= 6, f"low stock SQL too high: {qcount}"


def test_shortages_summary_aggregates_without_loading_rows(client):
    from modules.authz.models import User
    from modules.pos_shifts.models import PosShift, PosShiftShortage, PosShiftStatus, ShortageKind
    from modules.pos_shifts.shortages import shortages_summary
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        user = db.scalar(select(User).limit(1))
        assert user is not None
        shift = PosShift(user_id=int(user.id), status=PosShiftStatus.CLOSED)
        db.add(shift)
        db.flush()
        db.add(
            PosShiftShortage(
                shift_id=int(shift.id),
                kind=ShortageKind.CASH,
                shortage_amount=Decimal("4.500"),
                user_id=int(user.id),
            )
        )
        db.add(
            PosShiftShortage(
                shift_id=int(shift.id),
                kind=ShortageKind.BANK,
                shortage_amount=Decimal("2.250"),
                user_id=int(user.id),
            )
        )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            summary = shortages_summary(db)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    orm_loads = [
        s
        for s in statements
        if "from pos_shift_shortages" in s.lower()
        and "group by" not in s.lower()
        and "pos_shift_shortages.shift_id" in s.lower()
    ]
    assert summary.cash_total == Decimal("4.500")
    assert summary.bank_total == Decimal("2.250")
    assert summary.cash_count == 1
    assert summary.bank_count == 1
    assert summary.event_count == 2
    assert summary.total_shortage == Decimal("6.750")
    assert not orm_loads, f"shortages summary loaded shortage rows: {len(orm_loads)}"


def test_pos_catalog_products_skip_unused_columns(client):
    from modules.catalog.models import Product, ProductKind
    from modules.catalog.service import pos_visible_product_criteria
    from modules.sales.router_web import _pos_catalog_products

    Session = get_session_factory()
    with Session() as db:
        db.add(
            Product(
                name_ar=f"كاشير-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.FINAL_SELLABLE,
                sell_price=Decimal("7"),
                is_active=True,
                show_in_pos=True,
                seo_title="should-not-load",
            )
        )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            products = _pos_catalog_products(db, pos_visible_product_criteria())
            assert products
            assert products[0].name_ar
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    seo_loads = [s for s in statements if "products.seo_title" in s.lower()]
    assert not seo_loads, "POS catalog loaded unused product SEO columns"


def test_dashboard_query_count_bounded_with_sales_history(client):
    from modules.catalog.models import Product, ProductKind
    from modules.sales.models import Sale, SaleLine, SaleStatus

    Session = get_session_factory()
    with Session() as db:
        product = Product(
            name_ar=f"لوحة-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("9"),
            is_active=True,
        )
        db.add(product)
        db.flush()
        for _ in range(20):
            sale = Sale(status=SaleStatus.COMPLETED, total=Decimal("9.000"))
            db.add(sale)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("9"),
                    line_total=Decimal("9"),
                )
            )
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    try:
        _login(client)
        r = client.get("/", follow_redirects=True)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    assert r.status_code == 200
    qcount = int(r.headers.get("x-db-query-count") or 0)
    orm_line_loads = [
        s for s in statements if "sale_lines.id" in s.lower() and "from sale_lines" in s.lower()
    ]
    assert not orm_line_loads, f"dashboard loaded sale line rows: {len(orm_line_loads)}"
    assert qcount <= 180, f"dashboard SQL too high with sales history: {qcount}"


def test_orders_hub_kitchen_queries_do_not_grow_without_tickets(client):
    from modules.authz.models import User
    from modules.catalog.models import Product, ProductKind
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from modules.sales.models import Sale, SaleLine, SaleSource, SaleStatus
    from modules.sales.pos_orders_hub import list_pos_shift_orders_hub
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        shift = PosShift(
            user_id=int(admin.id),
            status=PosShiftStatus.OPEN,
            opening_cash=Decimal("0"),
            opened_at=datetime.now(timezone.utc),
        )
        db.add(shift)
        db.flush()
        product = Product(
            name_ar=f"محور-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("8"),
            is_active=True,
        )
        db.add(product)
        db.flush()
        for _ in range(12):
            sale = Sale(
                status=SaleStatus.DRAFT,
                source=SaleSource.POS,
                total=Decimal("8.000"),
                created_by_id=int(admin.id),
                pos_shift_id=int(shift.id),
            )
            db.add(sale)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("8"),
                    line_total=Decimal("8"),
                )
            )
        db.commit()
        admin_id = int(admin.id)
        shift_id = int(shift.id)

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            admin = db.get(User, admin_id)
            rows = list_pos_shift_orders_hub(
                db,
                pos_shift_id=shift_id,
                user=admin,
                user_id=admin_id,
                read_only=True,
            )
            assert len(rows) >= 12
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    kitchen_qs = [s for s in statements if "kitchen_tickets" in s.lower()]
    assert len(kitchen_qs) <= 2, f"hub kitchen queries grew per sale: {len(kitchen_qs)}"


def test_orders_hub_room_charges_skip_media_and_sale_reload(client):
    from modules.authz.models import User
    from modules.catalog.models import Product, ProductKind
    from modules.hotel.models import HotelRoom, RoomCharge
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from modules.sales.models import Sale, SaleContext, SaleLine, SaleSource, SaleStatus
    from modules.sales.pos_orders_hub import list_pos_shift_orders_hub
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        shift = db.scalar(
            select(PosShift).where(
                PosShift.user_id == admin.id,
                PosShift.status == PosShiftStatus.OPEN,
            )
        )
        if shift is None:
            shift = PosShift(
                user_id=int(admin.id),
                status=PosShiftStatus.OPEN,
                opening_cash=Decimal("0"),
                opened_at=datetime.now(timezone.utc),
            )
            db.add(shift)
            db.flush()
        product = Product(
            name_ar=f"شقة-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("11"),
            is_active=True,
        )
        db.add(product)
        db.flush()
        room = HotelRoom(number=f"R{uuid.uuid4().hex[:4]}", is_active=True)
        db.add(room)
        db.flush()
        sale = Sale(
            status=SaleStatus.COMPLETED,
            source=SaleSource.POS,
            context_type=SaleContext.ROOM,
            total=Decimal("11.000"),
            created_by_id=int(admin.id),
            pos_shift_id=int(shift.id),
            room_id=int(room.id),
        )
        db.add(sale)
        db.flush()
        db.add(
            SaleLine(
                sale_id=int(sale.id),
                product_id=int(product.id),
                quantity=Decimal("1"),
                unit_price=Decimal("11"),
                line_total=Decimal("11"),
            )
        )
        db.add(
            RoomCharge(
                sale_id=int(sale.id),
                room_id=int(room.id),
                is_settled=False,
            )
        )
        db.commit()
        admin_id = int(admin.id)
        shift_id = int(shift.id)

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            admin = db.get(User, admin_id)
            rows = list_pos_shift_orders_hub(
                db,
                pos_shift_id=shift_id,
                user=admin,
                user_id=admin_id,
                read_only=True,
            )
            assert rows
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    media_qs = [s for s in statements if "hotel_room_media" in s.lower()]
    sale_reloads = [
        s
        for s in statements
        if "from sales" in s.lower()
        and "sales.id in" in s.lower()
        and "sales.status" in s.lower()
    ]
    assert not media_qs, f"hub loaded room media: {len(media_qs)}"
    assert not sale_reloads, f"hub reloaded sales via room charges: {len(sale_reloads)}"


def test_sort_sale_lines_batches_categories(client):
    from modules.catalog.models import Product, ProductCategory, ProductKind
    from modules.sales.models import Sale, SaleLine, SaleStatus
    from modules.sales.receipt_layout import sort_sale_lines_for_display
    from sqlalchemy.orm import selectinload
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        root = ProductCategory(name_ar=f"جذر-{uuid.uuid4().hex[:4]}", sort_order=1)
        db.add(root)
        db.flush()
        child = ProductCategory(
            name_ar=f"فرع-{uuid.uuid4().hex[:4]}",
            parent_id=int(root.id),
            sort_order=1,
        )
        db.add(child)
        db.flush()
        sale = Sale(status=SaleStatus.DRAFT, total=Decimal("0"))
        db.add(sale)
        db.flush()
        for i in range(12):
            product = Product(
                name_ar=f"سلة-{i}-{uuid.uuid4().hex[:4]}",
                unit="قطعة",
                kind=ProductKind.FINAL_SELLABLE,
                sell_price=Decimal("5"),
                category_id=int(child.id),
                is_active=True,
            )
            db.add(product)
            db.flush()
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("5"),
                    line_total=Decimal("5"),
                )
            )
        db.commit()
        sale_id = int(sale.id)

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            sale = db.scalar(
                select(Sale)
                .where(Sale.id == sale_id)
                .options(selectinload(Sale.lines).selectinload(SaleLine.product))
            )
            ordered = sort_sale_lines_for_display(db, list(sale.lines))
            assert len(ordered) == 12
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    cat_qs = [s for s in statements if "product_categories" in s.lower()]
    assert len(cat_qs) <= 2, f"cart sort queried categories per line: {len(cat_qs)}"


def test_dashboard_collect_reuses_payment_methods(client):
    from app.dashboard_stats import collect

    Session = get_session_factory()
    engine = get_engine()
    statements, listener = _capture_sql(engine)
    try:
        with Session() as db:
            collect(db)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    pm_qs = [s for s in statements if "from payment_methods" in s.lower()]
    name_lookups = [s for s in pm_qs if "payment_methods.name_ar =" in s.lower()]
    assert len(pm_qs) <= 4, f"dashboard reloaded payment methods: {len(pm_qs)}"
    assert not name_lookups, (
        f"dashboard looked up payment methods by name: {len(name_lookups)}"
    )


def test_badge_counts_loads_unresolved_activities_once(client):
    from modules.authz.models import User
    from modules.dashboard_notify.constants import INVENTORY, PURCHASES
    from modules.dashboard_notify.models import DashboardActivity
    from modules.dashboard_notify.service import badge_counts
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        db.add(
            DashboardActivity(
                section_key=PURCHASES,
                event_type="change",
                ref_id=1,
                note="شارة شراء",
            )
        )
        db.add(
            DashboardActivity(
                section_key=INVENTORY,
                event_type="change",
                ref_id=2,
                note="شارة مخزون",
            )
        )
        db.commit()
        admin_id = int(admin.id)

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            badge_counts(db, admin_id)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    activity_qs = [s for s in statements if "dashboard_activities" in s.lower()]
    assert len(activity_qs) <= 1, (
        f"badge counts loaded unresolved activities more than once: {len(activity_qs)}"
    )


def test_pos_get_skips_orders_hub_rows_until_modal_fetch(client):
    """GET /pos يعرض شاشة الكاشير دون بناء صفوف مركز الطلبات؛ النافذة تجلبها لاحقاً."""
    from modules.authz.models import User
    from modules.catalog.models import Product, ProductKind
    from modules.pos_shifts.models import PosShift, PosShiftStatus
    from modules.sales.models import Sale, SaleLine, SaleSource, SaleStatus
    from sqlalchemy import select

    _login(client)
    _open_admin_shift()
    Session = get_session_factory()
    sale_ids: list[int] = []
    with Session() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        shift = db.scalar(
            select(PosShift).where(
                PosShift.user_id == admin.id,
                PosShift.status == PosShiftStatus.OPEN,
            )
        )
        assert shift is not None
        product = Product(
            name_ar=f"مركز-{uuid.uuid4().hex[:4]}",
            unit="قطعة",
            kind=ProductKind.FINAL_SELLABLE,
            sell_price=Decimal("11"),
            is_active=True,
        )
        db.add(product)
        db.flush()
        for i in range(12):
            sale = Sale(
                status=SaleStatus.COMPLETED,
                source=SaleSource.POS,
                total=Decimal("11.000"),
                created_by_id=int(admin.id),
                pos_shift_id=int(shift.id),
                final_invoice_number=f"HUBSKIP-{uuid.uuid4().hex[:8]}-{i}",
            )
            db.add(sale)
            db.flush()
            sale_ids.append(int(sale.id))
            db.add(
                SaleLine(
                    sale_id=int(sale.id),
                    product_id=int(product.id),
                    quantity=Decimal("1"),
                    unit_price=Decimal("11"),
                    line_total=Decimal("11"),
                )
            )
        db.commit()
        shift_id = int(shift.id)

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    try:
        page = client.get("/pos", follow_redirects=True)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    assert page.status_code == 200
    html = page.text
    assert "pos-all-orders-dialog" in html
    assert "جميع الطلبات" in html
    hub_line_loads = [
        s
        for s in statements
        if "from sale_lines" in s.lower() and "sale_id in" in s.lower()
    ]
    assert not hub_line_loads, (
        f"GET /pos loaded hub sale lines before the modal: {len(hub_line_loads)}"
    )

    hub = client.get(f"/pos/orders-hub?shift_id={shift_id}", follow_redirects=True)
    assert hub.status_code == 200
    for sale_id in sale_ids:
        assert f"#{sale_id}" in hub.text


def test_dashboard_collect_does_not_write_or_reload_wallets(client):
    from app.dashboard_stats import collect
    from modules.payments.models import PaymentMethod
    from sqlalchemy import select

    Session = get_session_factory()
    with Session() as db:
        wallets = list(db.scalars(select(PaymentMethod)).all())
        for pm in wallets:
            if (pm.name_ar or "") in ("كاش", "توا"):
                pm.show_on_dashboard = False
        db.commit()

    engine = get_engine()
    statements, listener = _capture_sql(engine)
    try:
        with Session() as db:
            collect(db)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    writes = [
        s
        for s in statements
        if s.lstrip().lower().startswith("update payment_methods")
    ]
    pm_qs = [s for s in statements if "from payment_methods" in s.lower()]
    ref_qs = [
        s
        for s in statements
        if "products.reference_unit_cost" in s.lower()
        and "from products" in s.lower()
    ]
    asset_line_qs = [
        s
        for s in statements
        if "from purchase_lines" in s.lower() and "purchase_lines.id" in s.lower()
    ]
    assert not writes, f"dashboard GET wrote payment methods: {writes}"
    assert len(pm_qs) <= 2, f"dashboard reloaded payment methods: {len(pm_qs)}"
    assert len(ref_qs) <= 1, f"dashboard reloaded reference costs: {len(ref_qs)}"
    assert len(asset_line_qs) <= 2, (
        f"dashboard reloaded asset purchase lines: {len(asset_line_qs)}"
    )


def test_inventory_value_loads_product_ids_only(client):
    from modules.reporting.queries import inventory_value

    _seed_lots(8)
    engine = get_engine()
    statements, listener = _capture_sql(engine)
    Session = get_session_factory()
    try:
        with Session() as db:
            inventory_value(db)
    finally:
        from sqlalchemy import event

        event.remove(engine, "after_cursor_execute", listener)
    wide_product_loads = [
        s
        for s in statements
        if "from products" in s.lower() and "products.sku" in s.lower()
    ]
    assert not wide_product_loads, "inventory_value loaded unused product columns"
    joined = "\n".join(statements).lower()
    assert "direct_purchase_enabled" in joined

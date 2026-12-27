"""Settlement reads must not stop at an arbitrary number of candidate invoices."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event, insert
from sqlalchemy.orm import Session

from infra.db import Base
from infra.model_registry import import_all_models
from modules.catalog.models import Product, ProductCategory, ProductKind
from modules.customers.models import Customer, LoyaltyTransaction, LoyaltyTxnKind
from modules.hotel import settle_index
from modules.hotel.booking_models import HotelBooking, HotelBookingService, HotelProperty
from modules.hotel.models import HotelRoom, RoomCharge
from modules.payments.models import PaymentMethod, SalePayment
from modules.refunds.models import SaleReturn
from modules.sales.models import Sale, SaleContext, SaleLine, SaleStatus
from modules.settings.service import invalidate_settings_cache


@pytest.fixture
def db():
    import_all_models()
    invalidate_settings_cache()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([HotelProperty(id=1, name_ar="Hotel"), PaymentMethod(id=1, name_ar="Cash")])
        session.flush()
        session.add(HotelRoom(id=1, number="101", property_id=1))
        session.flush()
        yield session
    engine.dispose()
    invalidate_settings_cache()


def _sales(db, ids):
    db.execute(insert(Sale), [
        dict(id=i, context_type=SaleContext.ROOM, status=SaleStatus.COMPLETED, total=10)
        for i in ids
    ])


@pytest.mark.parametrize("linked", [True, False], ids=["charges", "unlinked"])
def test_open_invoices_survive_newer_paid_history(db, linked):
    count = 405
    # More eligible invoices than the old cap, hidden behind another cap's worth of paid ones.
    _sales(db, range(1, count * 2 + 1))
    if linked:
        db.execute(insert(RoomCharge), [
            dict(room_id=1, sale_id=i, guest_name_snapshot="Guest")
            for i in range(1, count * 2 + 1)
        ])
    db.execute(insert(SalePayment), [
        dict(sale_id=i, amount=10, payment_method_id=1)
        for i in range(count + 1, count * 2 + 1)
    ])
    hydrated_sale_ids = set()

    @event.listens_for(db, "loaded_as_persistent")
    def track_sale_loads(_session, obj):
        if isinstance(obj, Sale):
            hydrated_sale_ids.add(obj.id)

    rooms, guests, unlinked, total = settle_index.load_settle_index(db)
    rows = rooms.get(1, []) if linked else unlinked
    assert [row.sale_id for row in rows] == list(range(count, 0, -1))
    assert guests == ({1: ["Guest"]} if linked else {})
    assert total == (0 if linked else count * 10)
    assert not any(i > count for i in hydrated_sale_ids)


def test_meal_eligibility_and_net_balances(db):
    _sales(db, range(1, 13))
    db.add_all([
        Customer(id=1, phone="001"),
        HotelBooking(id=1, reference="B1", guest_name="Guest", room_id=1,
                     check_in=date(2026, 1, 1), check_out=date(2026, 1, 2)),
        ProductCategory(id=1, name_ar="Breakfast"),
    ])
    db.flush()
    db.add_all([
        Product(id=1, name_ar="Eggs", category_id=1, kind=ProductKind.FINAL_SELLABLE),
        Product(id=2, name_ar="Laundry", kind=ProductKind.FINAL_SELLABLE),
        RoomCharge(sale_id=1, room_id=1, booking_id=1, guest_name_snapshot=" Guest "),
        RoomCharge(sale_id=2, room_id=1, service_code=" laundry "),
        RoomCharge(sale_id=3, room_id=1),
        RoomCharge(sale_id=4, room_id=1, is_settled=True),
        RoomCharge(sale_id=11, room_id=1, note="فاتورة مغسلة"),
        HotelBookingService(sale_id=5, booking_id=1, name_ar="Legacy", service_code="LAUNDRY"),
        HotelBookingService(sale_id=6, booking_id=1, name_ar="فاتورة مغسلة"),
    ])
    db.execute(Sale.__table__.update().where(Sale.id.in_([3, 10])).values(status=SaleStatus.CANCELLED))
    db.execute(Sale.__table__.update().where(Sale.id == 12).values(context_type=SaleContext.TABLE))
    db.execute(Sale.__table__.update().where(Sale.id == 1).values(customer_id=1))
    db.add_all([
        SaleLine(sale_id=sid, product_id=pid, quantity=1, unit_price=10, line_total=10)
        for sid, pid in [(1, 1), (7, 2), (8, 1), (8, 2)]
    ])
    db.add_all([
        SalePayment(sale_id=1, payment_method_id=1, amount=2),
        SaleReturn(original_sale_id=1, total=1),
        LoyaltyTransaction(sale_id=1, customer_id=1, kind=LoyaltyTxnKind.REDEEM, points=-5),
        LoyaltyTransaction(sale_id=1, customer_id=1, kind=LoyaltyTxnKind.EARN, points=2),
        SaleReturn(original_sale_id=9, total=12),
        SalePayment(sale_id=8, payment_method_id=1, amount=Decimal("3.125")),
    ])
    db.flush()

    rooms, guests, unlinked, total = settle_index.load_settle_index(db)
    assert list(rooms) == [1]
    assert [(r.sale_id, r.outstanding, r.is_breakfast, r.booking_id, r.can_settle)
            for r in rooms[1]] == [(1, Decimal("6.500"), True, 1, True)]
    assert guests == {1: ["Guest"]}
    assert [(r.sale_id, r.outstanding) for r in unlinked] == [(8, Decimal("6.875"))]
    assert total == Decimal("6.875")


def test_total_helpers_include_unlinked_and_load_index_once(monkeypatch):
    charges = {1: [SimpleNamespace(outstanding=Decimal("2.001"))],
               2: [SimpleNamespace(outstanding=Decimal("4.125"))]}
    unlinked = Decimal("1.2345")
    db = object()
    load = Mock(return_value=(charges, {}, [], unlinked))
    monkeypatch.setattr(settle_index, "load_settle_index", load)
    assert settle_index.settlement_total({}, Decimal(0)).as_tuple().exponent == -3
    assert settle_index.settlement_total(charges, unlinked) == Decimal("7.360")
    assert settle_index.load_room_settlement_total(db) == Decimal("7.360")
    load.assert_called_once_with(db)

"""المغسلة لا تدخل تسوية المطعم — دينها على الحجز فقط."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.hotel.folio import is_laundry_service
from modules.hotel.laundry_service import sale_is_hotel_laundry


def test_laundry_product_names_detected():
    assert is_laundry_service("مغسلة — تي شيرت")
    assert is_laundry_service("فاتورة مغسلة #3813")
    assert not is_laundry_service("افطار نزيل")
    assert not is_laundry_service("عصير مانجو")


def test_sale_is_hotel_laundry_by_lines():
    db = MagicMock()
    db.get.return_value = None
    db.scalar.return_value = None
    sale = SimpleNamespace(
        id=3813,
        lines=[
            SimpleNamespace(
                product=SimpleNamespace(name_ar="مغسلة — تي شيرت"),
                product_id=1,
                product_name=None,
                name_ar=None,
            ),
            SimpleNamespace(
                product=SimpleNamespace(name_ar="مغسلة — فستان"),
                product_id=2,
                product_name=None,
                name_ar=None,
            ),
        ],
    )
    assert sale_is_hotel_laundry(db, sale) is True


def test_sale_is_hotel_laundry_by_booking_service():
    db = MagicMock()
    db.scalar.side_effect = [
        SimpleNamespace(service_code="LAUNDRY", name_ar="فاتورة مغسلة #1"),
    ]
    sale = SimpleNamespace(id=99, lines=[])
    assert sale_is_hotel_laundry(db, sale) is True


def test_mixed_sale_not_laundry_only():
    db = MagicMock()
    db.get.return_value = None
    db.scalar.return_value = None
    sale = SimpleNamespace(
        id=1,
        lines=[
            SimpleNamespace(
                product=SimpleNamespace(name_ar="مغسلة — قميص"),
                product_id=1,
                product_name=None,
                name_ar=None,
            ),
            SimpleNamespace(
                product=SimpleNamespace(name_ar="عصير"),
                product_id=2,
                product_name=None,
                name_ar=None,
            ),
        ],
    )
    assert sale_is_hotel_laundry(db, sale) is False

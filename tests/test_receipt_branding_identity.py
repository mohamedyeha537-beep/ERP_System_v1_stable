"""هوية فاتورة المغسلة = فندق؛ فاتورة المطعم على الشقة = مطعم."""
from __future__ import annotations

from types import SimpleNamespace

from modules.branding.service import sale_uses_hotel_receipt_branding
from modules.hotel.folio import is_laundry_service


class _FakeDB:
    def __init__(self, svc=None):
        self._svc = svc

    def scalar(self, *_a, **_k):
        return self._svc


def test_is_laundry_service_keywords():
    assert is_laundry_service("فاتورة مغسلة #24")
    assert is_laundry_service("مغسلة — قميص")
    assert not is_laundry_service("فاتورة مطعم #10")


def test_laundry_sale_uses_hotel_branding_via_service_code():
    sale = SimpleNamespace(id=24, lines=[])
    svc = SimpleNamespace(service_code="LAUNDRY", name_ar="فاتورة مغسلة #24")
    assert sale_uses_hotel_receipt_branding(_FakeDB(svc), sale) is True


def test_restaurant_room_charge_keeps_restaurant_branding():
    sale = SimpleNamespace(id=10, lines=[])
    svc = SimpleNamespace(service_code="POS_RESTAURANT", name_ar="فاتورة #10")
    assert sale_uses_hotel_receipt_branding(_FakeDB(svc), sale) is False


def test_laundry_detected_from_product_lines():
    lines = [
        SimpleNamespace(
            product=SimpleNamespace(name_ar="مغسلة — قميص"),
            line_note=None,
        ),
        SimpleNamespace(
            product=SimpleNamespace(name_ar="مغسلة — بنطلون"),
            line_note=None,
        ),
    ]
    sale = SimpleNamespace(id=99, lines=lines)
    assert sale_uses_hotel_receipt_branding(_FakeDB(None), sale) is True


def test_food_lines_not_hotel_branding():
    lines = [
        SimpleNamespace(
            product=SimpleNamespace(name_ar="شاي"),
            line_note=None,
        ),
    ]
    sale = SimpleNamespace(id=7, lines=lines)
    assert sale_uses_hotel_receipt_branding(_FakeDB(None), sale) is False

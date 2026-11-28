"""اختبار تمييز الإفطار ومنطق تكلفة الفندق."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from decimal import Decimal

from modules.hotel.breakfast_settle import (
    product_is_hotel_breakfast,
    resolve_settle_tab,
    sale_is_hotel_breakfast,
    sale_looks_like_hotel_breakfast,
    split_charges_by_breakfast,
    text_looks_like_breakfast,
)


class _FakeDb:
    def get(self, _model, _id):
        return None


def test_text_detects_breakfast():
    assert text_looks_like_breakfast("افطار نزيل فندق شخص واحد")
    assert text_looks_like_breakfast("إفطار")
    assert text_looks_like_breakfast("Hotel Breakfast")
    assert not text_looks_like_breakfast("توم اهوك")
    assert not text_looks_like_breakfast("عصير مانجو")


def test_product_flag_and_name():
    assert product_is_hotel_breakfast(
        SimpleNamespace(name_ar="وجبة", is_hotel_breakfast=True, category=None)
    )
    assert product_is_hotel_breakfast(
        SimpleNamespace(name_ar="افطار نزيل", is_hotel_breakfast=False, category=None)
    )
    assert not product_is_hotel_breakfast(
        SimpleNamespace(name_ar="ماء أكوافينا", is_hotel_breakfast=False, category=None)
    )


def test_sale_all_breakfast_lines():
    bf = SimpleNamespace(
        name_ar="افطار نزيل فندق شخص واحد",
        is_hotel_breakfast=False,
        category=None,
        product_id=1,
    )
    sale = SimpleNamespace(
        lines=[
            SimpleNamespace(product=bf, product_id=1, product_name=None, name_ar=None),
            SimpleNamespace(product=bf, product_id=1, product_name=None, name_ar=None),
        ]
    )
    with patch(
        "modules.hotel.breakfast_settle.hotel_breakfast_included_enabled",
        return_value=True,
    ):
        assert sale_is_hotel_breakfast(_FakeDb(), sale) is True
    assert sale_looks_like_hotel_breakfast(_FakeDb(), sale) is True


def test_sale_mixed_not_breakfast_only():
    bf = SimpleNamespace(
        name_ar="افطار", is_hotel_breakfast=True, category=None, product_id=1
    )
    other = SimpleNamespace(
        name_ar="عصير", is_hotel_breakfast=False, category=None, product_id=2
    )
    sale = SimpleNamespace(
        lines=[
            SimpleNamespace(product=bf, product_id=1, product_name=None, name_ar=None),
            SimpleNamespace(product=other, product_id=2, product_name=None, name_ar=None),
        ]
    )
    with patch(
        "modules.hotel.breakfast_settle.hotel_breakfast_included_enabled",
        return_value=True,
    ):
        assert sale_is_hotel_breakfast(_FakeDb(), sale) is False


def test_setting_off_disables_included_mode():
    bf = SimpleNamespace(
        name_ar="افطار نزيل",
        is_hotel_breakfast=True,
        category=None,
        product_id=1,
    )
    sale = SimpleNamespace(
        lines=[
            SimpleNamespace(product=bf, product_id=1, product_name=None, name_ar=None),
        ]
    )
    with patch(
        "modules.hotel.breakfast_settle.hotel_breakfast_included_enabled",
        return_value=False,
    ):
        assert sale_is_hotel_breakfast(_FakeDb(), sale) is False
    assert sale_looks_like_hotel_breakfast(_FakeDb(), sale) is True


def test_split_charges_by_breakfast_keeps_kinds_apart():
    breakfast, guest, bf_total, guest_total = split_charges_by_breakfast(
        {
            1: [
                SimpleNamespace(is_breakfast=True, outstanding=Decimal("12.5")),
                SimpleNamespace(is_breakfast=False, outstanding=Decimal("40")),
            ],
            2: [
                SimpleNamespace(is_breakfast=True, outstanding=Decimal("7.5")),
            ],
        }
    )
    assert list(breakfast.keys()) == [1, 2]
    assert list(guest.keys()) == [1]
    assert len(breakfast[1]) == 1
    assert len(guest[1]) == 1
    assert 2 not in guest
    assert bf_total == Decimal("20.000")
    assert guest_total == Decimal("40.000")


def test_resolve_settle_tab_defaults_to_guest_when_both_exist():
    assert resolve_settle_tab("", breakfast_count=2, guest_count=3, breakfast_enabled=True) == "guest"
    assert (
        resolve_settle_tab("breakfast", breakfast_count=2, guest_count=3, breakfast_enabled=True)
        == "breakfast"
    )
    assert (
        resolve_settle_tab("", breakfast_count=4, guest_count=0, breakfast_enabled=True)
        == "breakfast"
    )
    assert (
        resolve_settle_tab("breakfast", breakfast_count=1, guest_count=0, breakfast_enabled=False)
        == "guest"
    )


def test_period_bounds_use_local_calendar_day():
    from datetime import date

    from modules.hotel.breakfast_settle import _period_bounds

    start, end = _period_bounds(date(2026, 9, 1), date(2026, 9, 15))
    assert start is not None and end is not None
    assert end > start
    # نهاية 15 محلياً = بداية 16 UTC تقريباً
    assert end.day in (15, 16)


def test_breakfast_text_match_detects_included_label():
    assert text_looks_like_breakfast("إفطار مشمول — شقة #404 — فاتورة مطعم #3468")
    assert text_looks_like_breakfast("تكلفة إفطار فندق على حساب شقة #501")
    assert not text_looks_like_breakfast("فاتورة مغسلة #3515")

"""فئات تكلفة الشركة — توجيه الرسوم إلى الشركة أو النزيل."""

from __future__ import annotations

from modules.hotel.company_cost_categories import (
    DEFAULT_CATEGORIES,
    company_covers_service,
    parse_covered_codes,
)


def test_default_categories_include_four():
    codes = {c["code"] for c in DEFAULT_CATEGORIES}
    assert codes >= {"ACCOMMODATION", "DAMAGES", "MEALS", "LAUNDRY"}


def test_parse_covered_codes_json_and_list():
    assert parse_covered_codes('["ACCOMMODATION","MEALS"]') == [
        "ACCOMMODATION",
        "MEALS",
    ]
    assert parse_covered_codes(["laundry", "damages"]) == ["LAUNDRY", "DAMAGES"]


class _FakeCat:
    def __init__(self, code, service_codes):
        self.code = code
        self.service_codes = tuple(service_codes)
        self.name_ar = code
        self.sort_order = 1
        self.is_active = True


def test_company_covers_damage_when_damages_selected(monkeypatch):
    import modules.hotel.company_cost_categories as mod

    monkeypatch.setattr(
        mod,
        "list_company_cost_categories",
        lambda db, active_only=False: [
            _FakeCat("DAMAGES", ["DAMAGE", "VIOLATION"]),
            _FakeCat("LAUNDRY", ["LAUNDRY"]),
        ],
    )
    assert company_covers_service(
        None, covered_codes=["DAMAGES", "MEALS"], service_code="VIOLATION"
    )
    assert not company_covers_service(
        None, covered_codes=["MEALS"], service_code="VIOLATION"
    )
    assert company_covers_service(
        None, covered_codes=["LAUNDRY"], service_code="LAUNDRY"
    )
    assert not company_covers_service(
        None, covered_codes=["ACCOMMODATION"], service_code="POS_RESTAURANT"
    )

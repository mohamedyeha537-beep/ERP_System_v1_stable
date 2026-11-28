"""سياسة طباعة المطبخ: مشروبات / معجنات (بيتزا+باقيت) / مشويات."""
from __future__ import annotations

import pytest

from modules.kds.section_rules import suggest_section_code


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("المقهى", "DRINKS"),
        ("مشروبات ساخنة", "DRINKS"),
        ("عصائر طبيعية", "DRINKS"),
        ("البيتزا", "PASTA"),
        ("باقيت دجاج", "PASTA"),
        ("باجيت لحم", "PASTA"),
        ("البرجر", "GRILL"),
        ("مقبلات باردة", "GRILL"),
        ("شوربة عدس", "GRILL"),
        ("أسماك", "GRILL"),
        ("الباستا", "GRILL"),
        ("مكرونة", "GRILL"),
        ("مكرونة سباقيتي", "GRILL"),
        ("سباقيتي فواكه البحر", "GRILL"),
        ("سلطة فتوش", "GRILL"),
        ("لحوم مشوية", "GRILL"),
    ],
)
def test_suggest_section_code_three_way_policy(name: str, expected: str) -> None:
    assert suggest_section_code(name) == expected

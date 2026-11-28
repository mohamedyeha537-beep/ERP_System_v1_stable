"""تقرير تجاوز أسعار الفندق."""
from __future__ import annotations

from modules.hotel.price_override_report import _extract_override_note


def test_extract_override_note() -> None:
    notes = "ملاحظة عامة\nخصم أدمن: سعر خاص (−40.000 د.ل)\nسطر آخر"
    assert _extract_override_note(notes).startswith("خصم أدمن:")
    assert _extract_override_note(None) == ""
    assert _extract_override_note("بدون تجاوز") == ""

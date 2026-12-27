"""صف أزرار الطاولة: إرسال + نقل + شقة في صف واحد بنص بلا التفاف."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_table_action_row_has_three_actions_and_nowrap_css() -> None:
    row = (ROOT / "app/templates/pos_table_action_row.html").read_text(encoding="utf-8")
    assert "pos-table-action-row" in row
    assert "إرسال للتجهيز" in row
    assert "نقل لطاولة أخرى" in row
    assert "تسجيل على حساب الشقة" in row
    assert 'action="/pos/send-kitchen"' in row
    assert 'action="/pos/settle-as-room"' in row
    assert "pos-table-xfer-open" in row

    sidebar = (ROOT / "app/templates/pos_sidebar.html").read_text(encoding="utf-8")
    assert '{% include "pos_table_action_row.html" %}' in sidebar
    assert "pos-meta-preview-row" in sidebar
    assert "معاينة" in sidebar

    css = (ROOT / "app/static/pos.css").read_text(encoding="utf-8")
    assert ".pos-table-action-row" in css
    assert ".pos-meta-preview-row" in css
    assert "flex-wrap: nowrap" in css
    assert "white-space: nowrap" in css
    assert "font-size: 0.66rem" in css

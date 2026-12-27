"""قائمة أصناف نقل الطاولة يجب أن تُظهر الاسم بوضوح وليس مضغوطاً."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_checkbox_inputs_are_not_stretched_to_full_field_width() -> None:
    """عرض 100% على كل input يمدّ مربع اختيار الصنف ويسحق اسم الصنف في نافذة النقل."""
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    assert 'input[type="checkbox"]' in css
    assert 'input[type="radio"]' in css
    block_start = css.find('input[type="checkbox"]')
    block = css[block_start : block_start + 280]
    assert "width: auto" in block
    assert "max-width: none" in block


def test_transfer_line_picker_keeps_item_name_readable() -> None:
    html = (ROOT / "app/templates/pos.html").read_text(encoding="utf-8")
    css = (ROOT / "app/static/pos.css").read_text(encoding="utf-8")
    assert "pos-xfer-line-row" in html
    assert "pos-xfer-line-name" in html
    assert ".pos-xfer-line-row" in css
    assert ".pos-xfer-line-name" in css
    name_rule_at = css.find(".pos-xfer-line-name")
    name_rule = css[name_rule_at : name_rule_at + 220]
    assert "min-width: 0" in name_rule
    pos_html = (ROOT / "app/templates/pos.html").read_text(encoding="utf-8")
    assert "pos.css?v=11" in pos_html
    base_pos = (ROOT / "app/templates/base_pos.html").read_text(encoding="utf-8")
    assert "app.css?v=33" in base_pos

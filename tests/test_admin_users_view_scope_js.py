"""نطاق الواجهة لا يُعاد قسراً إلى both عند دور أمين خزينة."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_admin_users_js_does_not_force_both_for_treasury() -> None:
    html = (ROOT / "app/templates/admin_users.html").read_text(encoding="utf-8")
    assert 'viewSel.value = "both"' not in html
    assert "js-view-scope-select" in html
    assert "syncKdsScope" in html


def test_edit_form_binds_selected_view_scope_from_user() -> None:
    html = (ROOT / "app/templates/admin_users.html").read_text(encoding="utf-8")
    assert "{% if current_view_scope == code %}selected{% endif %}" in html
    assert "اختيار <strong>مطعم فقط</strong> يُحفظ ويُطبَّق حتى مع دور أمين خزينة" in html

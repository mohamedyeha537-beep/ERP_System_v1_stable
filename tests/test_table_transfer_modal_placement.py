"""نافذة نقل الطاولة يجب ألا تكون داخل void-modal المخفي."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_table_transfer_dialog_not_nested_in_hidden_void_modal() -> None:
    """showModal داخل #pos-void-modal[hidden] لا يظهر للمستخدم."""
    html = (ROOT / "app/templates/pos.html").read_text(encoding="utf-8")
    void_start = html.find('id="pos-void-modal"')
    assert void_start != -1
    marker = '{% include "pos_void_modal.html" %}'
    m = html.find(marker)
    assert m != -1
    void_block_end = html.find("</div>", m)
    assert void_block_end != -1
    void_slice = html[void_start:void_block_end]
    assert "pos_table_transfer_modal" not in void_slice
    assert '{% include "pos_table_transfer_modal.html" %}' in html
    btn = (ROOT / "app/templates/pos_table_transfer_open_btn.html").read_text(encoding="utf-8")
    assert 'id="pos-table-xfer-open"' in btn

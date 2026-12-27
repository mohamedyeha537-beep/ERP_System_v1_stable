"""أمين الخزينة ذو catalog:write يرى روابط إضافة الأصناف."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_treasury_sidebar_exposes_new_product_when_catalog_write() -> None:
    html = (ROOT / "app/templates/_admin_sidebar.html").read_text(encoding="utf-8")
    assert "admin-sidebar-nav" in html
    nav = html.split('<nav class="admin-sidebar-nav">', 1)[1]
    clerk_block = nav.split("{% else %}", 1)[0]
    assert "catalog:write" in clerk_block
    assert "/catalog/products/new" in clerk_block
    assert "صنف جديد" in clerk_block


def test_treasury_nav_exposes_catalog_links() -> None:
    html = (ROOT / "app/templates/treasury/_nav.html").read_text(encoding="utf-8")
    assert "catalog:write" in html
    assert "/catalog/products/new" in html
    assert "صنف جديد" in html


def test_header_nav_allows_clerk_stock_group() -> None:
    html = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    assert "nav_stock and (nav_sales or _clerk)" in html
    assert 'href="/catalog/products/new"' in html

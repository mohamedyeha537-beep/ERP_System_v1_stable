"""منيو التصفح: ظهور الفئات + استبعاد إفطار النزلاء."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from modules.order_qr.service import (
    CHANNEL_DELIVERY,
    CHANNEL_ROOM,
    CHANNEL_TABLE,
    visible_browse_category_ids,
    visible_category_ids,
)


@pytest.fixture()
def client():
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def _cat(
    id: int,
    *,
    parent_id: int | None = None,
    show_in_browse_menu: bool = True,
    show_in_shop: bool = True,
    show_in_table_menu: bool = True,
    show_in_room_menu: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=id,
        parent_id=parent_id,
        show_in_browse_menu=show_in_browse_menu,
        show_in_shop=show_in_shop,
        show_in_table_menu=show_in_table_menu,
        show_in_room_menu=show_in_room_menu,
    )


def test_browse_visibility_hides_when_browse_flag_off() -> None:
    cafe = _cat(1, show_in_browse_menu=True)
    breakfast = _cat(2, show_in_browse_menu=False, show_in_room_menu=True)
    breakfast_child = _cat(3, parent_id=2, show_in_browse_menu=True, show_in_room_menu=True)
    db = SimpleNamespace()

    # visible_browse_category_ids accepts cats= override
    visible = visible_browse_category_ids(db, cats=[cafe, breakfast, breakfast_child])  # type: ignore[arg-type]
    assert 1 in visible
    assert 2 not in visible
    # child inherits parent browse flag
    assert 3 not in visible


def test_room_menu_keeps_breakfast_when_browse_hidden() -> None:
    breakfast = _cat(
        2,
        show_in_browse_menu=False,
        show_in_shop=False,
        show_in_table_menu=False,
        show_in_room_menu=True,
    )
    db = SimpleNamespace()
    # monkey via cats path only for browse; for channel use mock select — use _channel_flag path
    from modules.order_qr import service as oq

    cats = [breakfast]

    class _Scalars:
        def all(self):
            return cats

    class _DB:
        def scalars(self, *_a, **_k):
            return _Scalars()

    room_vis = visible_category_ids(_DB(), CHANNEL_ROOM)  # type: ignore[arg-type]
    shop_vis = visible_category_ids(_DB(), CHANNEL_DELIVERY)  # type: ignore[arg-type]
    table_vis = visible_category_ids(_DB(), CHANNEL_TABLE)  # type: ignore[arg-type]
    assert 2 in room_vis
    assert 2 not in shop_vis
    assert 2 not in table_vis
    assert oq._channel_flag(breakfast, CHANNEL_ROOM) is True


def test_menu_browse_page_hides_cards_with_css_and_filter(client) -> None:
    """فلتر الفئات يجب أن يخفي البطاقات فعلياً (display:none) وليس خاصية hidden فقط."""
    r = client.get("/menu")
    assert r.status_code == 200
    html = r.text
    assert "menu-cat-chip" in html or "لا توجد أصناف" in html
    # CSS override for flex cards
    assert "shop-card[hidden]" in html or "is-filtered-out" in html
    assert "display: none" in html.lower() or "display:none" in html.lower()


def test_menu_browse_page_exposes_section_subcategory_bar(client) -> None:
    """منيو التصفح يعرض شريط أقسام رئيسية + شريط فرعي للأقسام التي لها فروع."""
    r = client.get("/menu")
    assert r.status_code == 200
    html = r.text
    if "menu-cat-chip" not in html:
        pytest.skip("لا توجد فئات ظاهرة في منيو التصفح")
    assert 'id="menu-sub-bar"' in html
    assert "menu-sub-group" in html
    assert "data-parent=" in html


def test_build_sections_orders_roots_by_sort_order() -> None:
    """ترتيب الأقسام الرئيسية في المنيو يتبع sort_order ثم الاسم."""
    from modules.shop.service import _build_sections_and_categories

    cafe = SimpleNamespace(
        id=17, name_ar="المقهى", parent_id=None, sort_order=20, show_in_shop=True
    )
    restaurant = SimpleNamespace(
        id=16, name_ar="المطعم", parent_id=None, sort_order=10, show_in_shop=True
    )
    meat = SimpleNamespace(
        id=18, name_ar="اللحوم", parent_id=16, sort_order=0, show_in_shop=True
    )
    hot = SimpleNamespace(
        id=29, name_ar="مشروبات ساخنة", parent_id=17, sort_order=0, show_in_shop=True
    )
    p1 = SimpleNamespace(id=1, category_id=18)
    p2 = SimpleNamespace(id=2, category_id=29)
    sections, categories, filter_map = _build_sections_and_categories(
        [p1, p2], [restaurant, cafe, meat, hot]  # type: ignore[arg-type]
    )
    assert [c["name_ar"] for c in categories] == ["المطعم", "المقهى"]
    assert [s["name_ar"] for s in sections] == ["المطعم", "المقهى"]
    assert sections[0]["subcategories"][0]["name_ar"] == "اللحوم"
    assert sections[1]["subcategories"][0]["name_ar"] == "مشروبات ساخنة"
    assert set(filter_map["16"]) >= {16, 18}
    assert set(filter_map["17"]) >= {17, 29}

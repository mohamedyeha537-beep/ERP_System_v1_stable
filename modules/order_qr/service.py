"""خدمة قنوات الطلب QR: طاولة / شقة / كتالوج."""
from __future__ import annotations

import secrets
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import DiningTable, Product, ProductCategory, ProductKind
from modules.hotel.models import HotelRoom

Channel = Literal["delivery", "table", "room"]

CHANNEL_DELIVERY: Channel = "delivery"
CHANNEL_TABLE: Channel = "table"
CHANNEL_ROOM: Channel = "room"

DEPT_TABLE = "shop_table"
DEPT_ROOM = "shop_room"


class OrderQrError(Exception):
    pass


def _new_token() -> str:
    return secrets.token_urlsafe(18)[:24]


def ensure_table_qr_token(db: Session, table: DiningTable) -> str:
    tok = (getattr(table, "qr_token", None) or "").strip()
    if tok:
        return tok
    for _ in range(8):
        cand = _new_token()
        clash = db.scalar(
            select(DiningTable.id).where(DiningTable.qr_token == cand).limit(1)
        )
        if clash is None:
            table.qr_token = cand
            db.flush()
            return cand
    raise OrderQrError("تعذّر توليد رمز QR للطاولة.")


def ensure_room_qr_token(db: Session, room: HotelRoom) -> str:
    tok = (getattr(room, "qr_token", None) or "").strip()
    if tok:
        return tok
    for _ in range(8):
        cand = _new_token()
        clash = db.scalar(select(HotelRoom.id).where(HotelRoom.qr_token == cand).limit(1))
        if clash is None:
            room.qr_token = cand
            db.flush()
            return cand
    raise OrderQrError("تعذّر توليد رمز QR للشقة.")


def ensure_all_qr_tokens(db: Session) -> dict[str, int]:
    """يملأ رموز QR الناقصة لكل الطاولات والشقق."""
    n_t = n_r = 0
    tables = list(db.scalars(select(DiningTable)).all())
    for t in tables:
        before = (getattr(t, "qr_token", None) or "").strip()
        ensure_table_qr_token(db, t)
        if not before:
            n_t += 1
    rooms = list(db.scalars(select(HotelRoom)).all())
    for r in rooms:
        before = (getattr(r, "qr_token", None) or "").strip()
        ensure_room_qr_token(db, r)
        if not before:
            n_r += 1
    db.flush()
    return {"tables_new": n_t, "rooms_new": n_r}


def seed_dining_tables_to(db: Session, target: int = 20) -> int:
    """يضيف طاولات مرقّمة حتى يصل العدد الإجمالي إلى target."""
    existing = list(db.scalars(select(DiningTable)).all())
    names = {str(t.name_ar or "").strip() for t in existing}
    added = 0
    # أسماء رقمية 1..target
    for i in range(1, target + 1):
        label = str(i)
        if label in names:
            continue
        if len(existing) + added >= target:
            break
        t = DiningTable(
            name_ar=label,
            capacity=4,
            sort_order=i,
            is_active=True,
            qr_token=_new_token(),
        )
        db.add(t)
        added += 1
        names.add(label)
    # إن بقي نقص (أسماء غير رقمية كثيرة) أضف بأسماء إضافية
    while len(existing) + added < target:
        n = len(existing) + added + 1
        label = f"طاولة {n}"
        while label in names:
            n += 1
            label = f"طاولة {n}"
        db.add(
            DiningTable(
                name_ar=label,
                capacity=4,
                sort_order=n,
                is_active=True,
                qr_token=_new_token(),
            )
        )
        added += 1
        names.add(label)
    db.flush()
    return added


def get_table_by_qr(db: Session, token: str) -> DiningTable | None:
    tok = (token or "").strip()
    if not tok:
        return None
    return db.scalar(
        select(DiningTable).where(
            DiningTable.qr_token == tok,
            DiningTable.is_active.is_(True),
        )
    )


def get_room_by_qr(db: Session, token: str) -> HotelRoom | None:
    tok = (token or "").strip()
    if not tok:
        return None
    return db.scalar(
        select(HotelRoom).where(
            HotelRoom.qr_token == tok,
            HotelRoom.is_active.is_(True),
        )
    )


def table_order_url(base: str, token: str) -> str:
    return f"{base.rstrip('/')}/order/t/{token}"


def room_order_url(base: str, token: str) -> str:
    return f"{base.rstrip('/')}/order/r/{token}"


def menu_browse_url(base: str) -> str:
    """رابط منيو التصفح المشترك (بدون سلة) لكل الطاولات والشقق."""
    return f"{base.rstrip('/')}/menu"


def _channel_flag(cat: ProductCategory, channel: Channel) -> bool:
    if channel == CHANNEL_TABLE:
        return bool(getattr(cat, "show_in_table_menu", True))
    if channel == CHANNEL_ROOM:
        return bool(getattr(cat, "show_in_room_menu", True))
    return bool(cat.show_in_shop)


def visible_category_ids(db: Session, channel: Channel) -> frozenset[int]:
    cats = list(db.scalars(select(ProductCategory)).all())
    by_id = {int(c.id): c for c in cats}
    visible: set[int] = set()
    for cat in cats:
        cur: ProductCategory | None = cat
        ok = True
        while cur is not None:
            if not _channel_flag(cur, channel):
                ok = False
                break
            cur = by_id.get(int(cur.parent_id)) if cur.parent_id else None
        if ok:
            visible.add(int(cat.id))
    return frozenset(visible)


def visible_browse_category_ids(
    db: Session, *, cats: list[ProductCategory] | None = None
) -> frozenset[int]:
    """فئات منيو التصفح: اتحاد طاولات + شقق."""
    if cats is None:
        cats = list(db.scalars(select(ProductCategory)).all())
    by_id = {int(c.id): c for c in cats}
    visible: set[int] = set()
    for cat in cats:
        for channel in (CHANNEL_TABLE, CHANNEL_ROOM):
            cur: ProductCategory | None = cat
            ok = True
            while cur is not None:
                if not _channel_flag(cur, channel):
                    ok = False
                    break
                cur = by_id.get(int(cur.parent_id)) if cur.parent_id else None
            if ok:
                visible.add(int(cat.id))
                break
    return frozenset(visible)


def list_browse_menu_products(
    db: Session, *, visible: frozenset[int] | None = None
) -> list[Product]:
    """أصناف منيو التصفح المشترك (أسعار البيع الفعلية، بدون سلة)."""
    stmt = (
        select(Product)
        .options(selectinload(Product.category))
        .where(
            Product.kind == ProductKind.FINAL_SELLABLE,
            Product.is_active.is_(True),
            Product.sell_price.isnot(None),
        )
        .order_by(Product.name_ar.asc())
    )
    if visible is None:
        visible = visible_browse_category_ids(db)
    out: list[Product] = []
    for p in db.scalars(stmt).all():
        if p.category_id is not None and int(p.category_id) not in visible:
            continue
        out.append(p)
    return out


def build_browse_menu_sections(db: Session) -> dict[str, Any]:
    """أقسام + فئات + منتجات لصفحة /menu (تصفح فقط)."""
    from modules.shop.service import _build_sections_and_categories, _product_image_url

    all_cats = list(db.scalars(select(ProductCategory)).all())
    visible = visible_browse_category_ids(db, cats=all_cats)
    products = list_browse_menu_products(db, visible=visible)

    class _CatProxy:
        def __init__(self, c: ProductCategory, ok: bool):
            self.id = c.id
            self.name_ar = c.name_ar
            self.parent_id = c.parent_id
            self.sort_order = c.sort_order
            self.show_in_shop = ok

    proxied = [_CatProxy(c, int(c.id) in visible) for c in all_cats]
    sections, categories, filter_map = _build_sections_and_categories(
        products, proxied  # type: ignore[arg-type]
    )
    prod_payload: list[dict[str, Any]] = []
    for p in products:
        price = Decimal(str(p.sell_price)).quantize(Decimal("0.001"))
        prod_payload.append(
            {
                "id": int(p.id),
                "name_ar": p.name_ar,
                "sell_price": str(price),
                "image_url": _product_image_url(p),
                "category_id": int(p.category_id) if p.category_id else None,
                "category_name": p.category.name_ar if p.category else None,
            }
        )
    return {
        "sections": sections,
        "categories": categories,
        "filter_map": filter_map,
        "products": prod_payload,
    }


def effective_sell_price(product: Product, channel: Channel) -> Decimal | None:
    """سعر العرض: إفطار الفندق مجاني في منيو الشقق فقط."""
    if product.sell_price is None:
        return None
    if channel == CHANNEL_ROOM and bool(getattr(product, "is_hotel_breakfast", False)):
        return Decimal("0.000")
    return Decimal(str(product.sell_price)).quantize(Decimal("0.001"))


def list_channel_products(db: Session, channel: Channel) -> list[Product]:
    stmt = (
        select(Product)
        .options(selectinload(Product.category))
        .where(
            Product.kind == ProductKind.FINAL_SELLABLE,
            Product.is_active.is_(True),
            Product.sell_price.isnot(None),
        )
        .order_by(Product.name_ar.asc())
    )
    # للمتجر العام نحتفظ بشرط show_in_shop على المنتج
    if channel == CHANNEL_DELIVERY:
        stmt = stmt.where(Product.show_in_shop.is_(True))
    visible = visible_category_ids(db, channel)
    out: list[Product] = []
    for p in db.scalars(stmt).all():
        if p.category_id is not None and int(p.category_id) not in visible:
            continue
        # إفطار الفندق: يظهر في الشقق حتى لو أخفي من المتجر
        if channel == CHANNEL_DELIVERY and not p.show_in_shop:
            continue
        if channel != CHANNEL_ROOM and bool(getattr(p, "is_hotel_breakfast", False)):
            # الإفطار المجاني للنزلاء فقط — للطاولات/التوصيل يظهر بسعره إن كان show_in_shop
            pass
        out.append(p)
    return out


def active_booking_for_room_or_none(db: Session, room_id: int):
    from modules.hotel.booking_service import active_booking_for_room

    return active_booking_for_room(db, int(room_id))


def public_location_payload(
    *,
    channel: Channel,
    label: str,
    location_token: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "channel": channel,
        "location_label": label,
        "location_token": location_token,
        "skip_delivery": channel in (CHANNEL_TABLE, CHANNEL_ROOM),
        "charge_to_room": channel == CHANNEL_ROOM,
        "guest_phone_required": channel == CHANNEL_DELIVERY,
    }
    if extra:
        payload.update(extra)
    return payload


def finalize_table_qr_order(db: Session, session, table: DiningTable):
    """ينشئ فاتورة طاولة ONLINE ويرسلها لجلسة البيع + واتساب."""
    from modules.messaging.chat_order_service import (
        PHASE_SUBMITTED,
        attach_online_sale_to_open_shift,
        cart_lines,
        clear_cart_items,
        load_order_data,
        set_order_phase,
        _sync_sale_lines,
    )
    from modules.sales.models import SaleContext, SaleSource
    from modules.sales.service import create_draft_sale, send_draft_to_kitchen, SalesError
    from modules.shop.staff_notify import notify_shop_staff_new_order

    if not cart_lines(session):
        raise OrderQrError("السلة فارغة.")

    sale = None
    if session.sale_id:
        from modules.sales.service import get_draft_sale

        sale = get_draft_sale(db, int(session.sale_id))
    if sale is None:
        sale = create_draft_sale(db, user_id=None, source=SaleSource.ONLINE)
        session.sale_id = sale.id
    sale.context_type = SaleContext.TABLE
    sale.table_id = int(table.id)
    sale.external_order_id = f"qrtable:{session.id}"
    data = load_order_data(session)
    data["fulfillment"] = "DINE_IN"
    data["qr_channel"] = CHANNEL_TABLE
    data["table_id"] = int(table.id)
    data["table_name"] = table.name_ar
    session.order_json = __import__("json").dumps(data, ensure_ascii=False)
    sale = _sync_sale_lines(db, sale, session)
    try:
        send_draft_to_kitchen(db, sale.id, None)
    except SalesError:
        pass
    attach_online_sale_to_open_shift(db, sale)
    set_order_phase(session, PHASE_SUBMITTED)
    clear_cart_items(session)
    db.flush()
    try:
        notify_shop_staff_new_order(db, sale)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.notifications.hooks import emit_order_created

        emit_order_created(db, sale)
    except Exception:  # noqa: BLE001
        pass
    return sale


def finalize_room_qr_order(db: Session, session, room: HotelRoom):
    """طلب شقة: يُقيَّد على حساب الشقة (حجز نشط) + واتساب + جلسة البيع."""
    import json

    from modules.hotel.breakfast_settle import product_is_hotel_breakfast
    from modules.messaging.chat_order_service import (
        PHASE_SUBMITTED,
        attach_online_sale_to_open_shift,
        cart_lines,
        clear_cart_items,
        load_order_data,
        set_order_phase,
    )
    from modules.sales.models import SaleContext, SaleSource
    from modules.sales.service import (
        SalesError,
        add_line_to_sale,
        complete_sale,
        create_draft_sale,
        get_draft_sale,
        load_sale_with_lines,
        send_draft_to_kitchen,
    )
    from modules.shop.staff_notify import notify_shop_staff_new_order

    if not cart_lines(session):
        raise OrderQrError("السلة فارغة.")

    booking = active_booking_for_room_or_none(db, int(room.id))
    if booking is None:
        raise OrderQrError(
            "لا يوجد نزيل مقيم حالياً في هذه الشقة. الطلب متاح أثناء الإقامة فقط."
        )

    sale = None
    if session.sale_id:
        sale = get_draft_sale(db, int(session.sale_id))
    if sale is None:
        sale = create_draft_sale(db, user_id=None, source=SaleSource.ONLINE)
        session.sale_id = sale.id
    sale.context_type = SaleContext.ROOM
    sale.booking_id = int(booking.id)
    sale.external_order_id = f"qrroom:{session.id}"
    guest = (booking.guest_name or "").strip() or (session.guest_name or "").strip()

    data = load_order_data(session)
    data["fulfillment"] = "ROOM"
    data["qr_channel"] = CHANNEL_ROOM
    data["room_id"] = int(room.id)
    data["room_number"] = room.number
    session.order_json = json.dumps(data, ensure_ascii=False)

    # مزامنة البنود مع سعر مجاني للإفطار
    sale = load_sale_with_lines(db, sale.id)
    assert sale is not None
    for ln in list(sale.lines):
        db.delete(ln)
    db.flush()
    for ln in cart_lines(session):
        pid = int(ln.get("product_id") or 0)
        qty = Decimal(str(ln.get("qty") or 0))
        if pid <= 0 or qty <= 0:
            continue
        product = db.get(Product, pid)
        if product is None:
            continue
        add_line_to_sale(db, sale.id, pid, qty, user_id=None)
        sale = load_sale_with_lines(db, sale.id)
        assert sale is not None
        if product_is_hotel_breakfast(product):
            for sl in sale.lines:
                if int(sl.product_id) == pid:
                    sl.unit_price = Decimal("0.000")
                    sl.line_total = Decimal("0.000")
            sale.total = sum(
                (Decimal(str(x.line_total or 0)) for x in sale.lines),
                Decimal("0"),
            ).quantize(Decimal("0.001"))

    try:
        send_draft_to_kitchen(db, sale.id, None, room_session_ok=True)
    except SalesError:
        pass

    attach_online_sale_to_open_shift(db, sale)
    complete_sale(
        db,
        sale.id,
        None,
        pos_shift_id=sale.pos_shift_id,
        room_id=int(room.id),
        guest_name=guest or None,
        note=f"طلب QR شقة {room.number}",
    )
    set_order_phase(session, PHASE_SUBMITTED)
    clear_cart_items(session)
    db.flush()
    try:
        notify_shop_staff_new_order(db, sale)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.notifications.hooks import emit_order_created

        emit_order_created(db, sale)
    except Exception:  # noqa: BLE001
        pass
    return sale

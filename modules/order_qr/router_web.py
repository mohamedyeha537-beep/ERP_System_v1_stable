"""واجهات عامة لطلبات QR + لوحة إدارة بطاقات QR."""
from __future__ import annotations

import io
import zipfile
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.deps import DBSession, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import TABLES_MANAGE
from modules.catalog.models import DiningTable
from modules.hotel.models import HotelRoom
from modules.messaging.models import WebChatSession, WebChatSessionStatus
from modules.order_qr import service as oq
from modules.order_qr.qr_png import qr_data_uri, qr_png_bytes
from modules.shop.hours import assert_shop_accepting_orders, shop_hours_public_dict
from modules.shop.service import ShopError, shop_enabled

router = APIRouter(tags=["order-qr"])
admin_router = APIRouter(prefix="/admin/order-qr", tags=["order-qr-admin"])
api_router = APIRouter(prefix="/api/order", tags=["order-qr-api"])

_perm = require_permission(TABLES_MANAGE)


def _base_from_db(db: DBSession, request: Request) -> str:
    from modules.settings.service import get_setting

    configured = (get_setting(db, "public_base_url", "") or "").strip()
    if configured:
        return configured.rstrip("/")
    return str(request.base_url).rstrip("/")


def _render_order_page(
    request: Request,
    db: DBSession,
    *,
    channel: str,
    location_label: str,
    location_token: str,
    subtitle: str,
    extra: dict | None = None,
):
    from modules.branding.service import get_shop_branding

    enabled = shop_enabled(db)
    hours = shop_hours_public_dict(db)
    shop_brand = get_shop_branding(db)
    store = shop_brand["store_name"]
    loc = oq.public_location_payload(
        channel=channel,  # type: ignore[arg-type]
        label=location_label,
        location_token=location_token,
        extra=extra,
    )
    return templates.TemplateResponse(
        "shop.html",
        {
            "request": request,
            "enabled": enabled,
            "shop_hours": hours,
            "store_name": store,
            "chat_enabled": False,
            "shop_brand": shop_brand,
            "order_channel": loc,
            "order_subtitle": subtitle,
        },
    )


@router.get("/menu", response_class=HTMLResponse)
def menu_browse_page(request: Request, db: DBSession):
    """منيو تصفح مشترك لكل الطاولات والشقق — بدون سلة أو طلب."""
    from modules.branding.service import get_shop_branding

    shop_brand = get_shop_branding(db)
    store = shop_brand["store_name"]
    menu = oq.build_browse_menu_sections(db)
    return templates.TemplateResponse(
        "menu_browse.html",
        {
            "request": request,
            "store_name": store,
            "shop_brand": shop_brand,
            "sections": menu["sections"],
            "categories": menu["categories"],
            "filter_map": menu["filter_map"],
            "products": menu["products"],
        },
    )


@router.get("/order/t/{token}", response_class=HTMLResponse)
def order_table_page(token: str, request: Request, db: DBSession):
    table = oq.get_table_by_qr(db, token)
    if table is None:
        # محاولة إصلاح الرموز ثم إعادة المحاولة
        oq.ensure_all_qr_tokens(db)
        db.commit()
        table = oq.get_table_by_qr(db, token)
    if table is None:
        raise HTTPException(status_code=404, detail="طاولة غير موجودة أو غير نشطة.")
    return _render_order_page(
        request,
        db,
        channel=oq.CHANNEL_TABLE,
        location_label=f"طاولة {table.name_ar}",
        location_token=oq.ensure_table_qr_token(db, table),
        subtitle=f"اطلب مباشرة إلى طاولة {table.name_ar}",
        extra={"table_id": int(table.id), "table_name": table.name_ar},
    )


@router.get("/order/r/{token}", response_class=HTMLResponse)
def order_room_page(token: str, request: Request, db: DBSession):
    room = oq.get_room_by_qr(db, token)
    if room is None:
        oq.ensure_all_qr_tokens(db)
        db.commit()
        room = oq.get_room_by_qr(db, token)
    if room is None:
        raise HTTPException(status_code=404, detail="شقة غير موجودة أو غير نشطة.")
    booking = oq.active_booking_for_room_or_none(db, int(room.id))
    guest = (booking.guest_name if booking else None) or ""
    return _render_order_page(
        request,
        db,
        channel=oq.CHANNEL_ROOM,
        location_label=f"شقة {room.number}",
        location_token=oq.ensure_room_qr_token(db, room),
        subtitle=f"طلب على حساب شقة {room.number}",
        extra={
            "room_id": int(room.id),
            "room_number": room.number,
            "has_active_stay": booking is not None,
            "guest_name": guest,
        },
    )


# ── API (يُعاد استخدامه من shop.js عبر channel) ─────────────────────────────


class OrderSessionPayload(BaseModel):
    channel: str = Field(..., description="table or room")
    location_token: str


class OrderTokenPayload(BaseModel):
    token: str
    channel: str = "table"
    location_token: str = ""


class CartAddPayload(BaseModel):
    token: str
    product_id: int
    qty: str = "1"
    channel: str = "table"
    location_token: str = ""


class CartUpdatePayload(BaseModel):
    token: str
    product_id: int
    qty: str
    channel: str = "table"
    location_token: str = ""


class GuestPayload(BaseModel):
    token: str
    phone: str = Field("", max_length=40)
    name: str | None = Field(None, max_length=120)
    channel: str = "table"
    location_token: str = ""


class SubmitPayload(BaseModel):
    token: str
    channel: str
    location_token: str
    name: str | None = Field(None, max_length=120)
    phone: str | None = Field(None, max_length=40)


def _get_channel_session(db: DBSession, token: str, channel: str) -> WebChatSession:
    from modules.messaging.web_chat_service import get_session_by_token

    session = get_session_by_token(db, token)
    if session is None:
        raise HTTPException(status_code=404, detail="جلسة غير موجودة.")
    dept = (session.department or "").strip().lower()
    want = oq.DEPT_TABLE if channel == oq.CHANNEL_TABLE else oq.DEPT_ROOM
    if dept != want:
        raise HTTPException(status_code=400, detail="جلسة غير صالحة لهذه القناة.")
    return session


def _resolve_location(db: DBSession, channel: str, location_token: str):
    if channel == oq.CHANNEL_TABLE:
        table = oq.get_table_by_qr(db, location_token)
        if table is None:
            raise HTTPException(status_code=404, detail="الطاولة غير موجودة.")
        return table, None
    if channel == oq.CHANNEL_ROOM:
        room = oq.get_room_by_qr(db, location_token)
        if room is None:
            raise HTTPException(status_code=404, detail="الشقة غير موجودة.")
        return None, room
    raise HTTPException(status_code=400, detail="قناة غير صالحة.")


@api_router.post("/session")
def api_create_session(payload: OrderSessionPayload, db: DBSession):
    if not shop_enabled(db):
        raise HTTPException(status_code=403, detail="الطلبات غير متاحة حالياً.")
    ch = (payload.channel or "").strip().lower()
    if ch not in (oq.CHANNEL_TABLE, oq.CHANNEL_ROOM):
        raise HTTPException(status_code=400, detail="قناة غير صالحة.")
    _resolve_location(db, ch, payload.location_token)
    import secrets

    session = WebChatSession(
        token=secrets.token_urlsafe(32),
        status=WebChatSessionStatus.OPEN.value,
        department=oq.DEPT_TABLE if ch == oq.CHANNEL_TABLE else oq.DEPT_ROOM,
        order_phase="browse",
    )
    # حفظ موقع الطلب في order_json
    import json

    session.order_json = json.dumps(
        {
            "qr_channel": ch,
            "location_token": payload.location_token,
            "fulfillment": "DINE_IN" if ch == oq.CHANNEL_TABLE else "ROOM",
            "cart": [],
        },
        ensure_ascii=False,
    )
    db.add(session)
    db.commit()
    return {"ok": True, "token": session.token}


@api_router.get("/catalog")
def api_catalog(db: DBSession, channel: str = "table"):
    from modules.shop.service import _product_image_url, _product_ratings_map
    from modules.order_qr.service import (
        effective_sell_price,
        list_channel_products,
        visible_category_ids,
    )
    from modules.catalog.models import ProductCategory

    ch = (channel or "table").strip().lower()
    if ch not in (oq.CHANNEL_TABLE, oq.CHANNEL_ROOM, oq.CHANNEL_DELIVERY):
        ch = oq.CHANNEL_TABLE
    products = list_channel_products(db, ch)  # type: ignore[arg-type]
    ratings = _product_ratings_map(db, [int(p.id) for p in products])
    all_cats = list(db.scalars(select(ProductCategory)).all())
    visible = visible_category_ids(db, ch)  # type: ignore[arg-type]

    # أعِد استخدام باني الأقسام من المتجر مع فلتر القناة
    from modules.shop.service import _build_sections_and_categories

    # مؤقتاً: اعتبر show_in_shop = flag القناة عبر نسخة خفيفة
    class _CatProxy:
        def __init__(self, c, ok: bool):
            self.id = c.id
            self.name_ar = c.name_ar
            self.parent_id = c.parent_id
            self.sort_order = c.sort_order
            self.show_in_shop = ok

    proxied = [_CatProxy(c, int(c.id) in visible) for c in all_cats]
    sections, categories, filter_map = _build_sections_and_categories(products, proxied)  # type: ignore[arg-type]

    prod_payload = []
    for p in products:
        price = effective_sell_price(p, ch)  # type: ignore[arg-type]
        free = ch == oq.CHANNEL_ROOM and bool(getattr(p, "is_hotel_breakfast", False))
        r = ratings.get(int(p.id), {})
        prod_payload.append(
            {
                "id": int(p.id),
                "name_ar": p.name_ar,
                "sell_price": str(price if price is not None else "0"),
                "is_free": free,
                "is_hotel_breakfast": bool(getattr(p, "is_hotel_breakfast", False)),
                "image_url": _product_image_url(p),
                "category_id": int(p.category_id) if p.category_id else None,
                "category_name": p.category.name_ar if p.category else None,
                "avg_rating": r.get("avg_rating"),
                "rating_count": r.get("rating_count", 0),
            }
        )
    return {
        "ok": True,
        "channel": ch,
        "sections": sections,
        "categories": categories,
        "filter_map": filter_map,
        "products": prod_payload,
        "hours": shop_hours_public_dict(db),
        "referral_enabled": False,
    }


@api_router.get("/session")
def api_get_session(token: str, db: DBSession, channel: str = "table"):
    from modules.shop.service import session_state

    session = _get_channel_session(db, token, channel)
    st = session_state(db, session)
    st["channel"] = channel
    st["payment_methods"] = []
    st["delivery_zones"] = []
    return {"ok": True, "state": st}


def _assert_product_for_channel(db: DBSession, product_id: int, channel: str):
    from modules.catalog.models import Product
    from modules.catalog.service import assert_product_sellable

    product = db.get(Product, int(product_id))
    if product is None:
        raise HTTPException(status_code=404, detail="المنتج غير موجود.")
    visible = oq.visible_category_ids(db, channel)  # type: ignore[arg-type]
    if product.category_id is not None and int(product.category_id) not in visible:
        raise HTTPException(status_code=400, detail="الصنف غير معروض في هذه القائمة.")
    try:
        assert_product_sellable(product)
    except Exception as exc:
        # إفطار نزيل قد يكون مخفياً عن POS أحياناً — اسمح في قناة الشقة
        if not (
            channel == oq.CHANNEL_ROOM
            and bool(getattr(product, "is_hotel_breakfast", False))
        ):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return product


@api_router.post("/cart/add")
def api_cart_add(payload: CartAddPayload, db: DBSession):
    try:
        assert_shop_accepting_orders(db)
    except ShopError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    ch = (payload.channel or "table").strip().lower()
    session = _get_channel_session(db, payload.token, ch)
    product = _assert_product_for_channel(db, payload.product_id, ch)
    try:
        qty = Decimal(str(payload.qty or "1"))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail="كمية غير صالحة.") from exc

    from modules.messaging.chat_order_service import add_product_to_cart, load_order_data
    import json

    # سعر مجاني للإفطار في الشقق: عدّل بعد الإضافة
    add_product_to_cart(db, session, product, qty)
    if ch == oq.CHANNEL_ROOM and bool(getattr(product, "is_hotel_breakfast", False)):
        data = load_order_data(session)
        for ln in data.get("cart") or []:
            if int(ln.get("product_id") or 0) == int(product.id):
                ln["unit_price"] = "0.000"
                q = Decimal(str(ln.get("qty") or 0))
                ln["line_total"] = "0.000"
                ln["is_free"] = True
        session.order_json = json.dumps(data, ensure_ascii=False)
    db.commit()
    from modules.shop.service import session_state

    return {"ok": True, "state": session_state(db, session)}


@api_router.post("/cart/update")
def api_cart_update(payload: CartUpdatePayload, db: DBSession):
    ch = (payload.channel or "table").strip().lower()
    session = _get_channel_session(db, payload.token, ch)
    try:
        qty = Decimal(str(payload.qty))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail="كمية غير صالحة.") from exc
    from modules.messaging.chat_order_service import load_order_data
    import json

    data = load_order_data(session)
    cart = list(data.get("cart") or [])
    pid = int(payload.product_id)
    if qty <= 0:
        cart = [ln for ln in cart if int(ln.get("product_id") or 0) != pid]
    else:
        product = _assert_product_for_channel(db, pid, ch)
        unit = oq.effective_sell_price(product, ch)  # type: ignore[arg-type]
        if unit is None:
            raise HTTPException(status_code=400, detail="بدون سعر.")
        found = False
        for ln in cart:
            if int(ln.get("product_id") or 0) == pid:
                ln["qty"] = str(qty)
                ln["unit_price"] = str(unit)
                ln["line_total"] = str((qty * unit).quantize(Decimal("0.001")))
                found = True
                break
        if not found:
            cart.append(
                {
                    "product_id": pid,
                    "name_ar": product.name_ar or "",
                    "qty": str(qty),
                    "unit_price": str(unit),
                    "line_total": str((qty * unit).quantize(Decimal("0.001"))),
                }
            )
    data["cart"] = cart
    session.order_json = json.dumps(data, ensure_ascii=False)
    db.commit()
    from modules.shop.service import session_state

    return {"ok": True, "state": session_state(db, session)}


@api_router.post("/cart/clear")
def api_cart_clear(payload: OrderTokenPayload, db: DBSession):
    from modules.messaging.chat_order_service import clear_cart
    from modules.shop.service import session_state

    ch = (payload.channel or "table").strip().lower()
    session = _get_channel_session(db, payload.token, ch)
    clear_cart(session)
    db.commit()
    return {"ok": True, "state": session_state(db, session)}


@api_router.post("/checkout/guest")
def api_guest(payload: GuestPayload, db: DBSession):
    from modules.shop.service import session_state

    ch = (payload.channel or "table").strip().lower()
    session = _get_channel_session(db, payload.token, ch)
    name = (payload.name or "").strip()[:120]
    phone = (payload.phone or "").strip()
    if name:
        session.guest_name = name
    if phone:
        try:
            from modules.customers.service import require_valid_phone

            session.guest_phone = require_valid_phone(phone)
        except Exception:
            session.guest_phone = phone[:40]
    db.commit()
    return {"ok": True, "state": session_state(db, session)}


@api_router.post("/checkout/submit")
def api_submit(payload: SubmitPayload, db: DBSession):
    try:
        assert_shop_accepting_orders(db)
    except ShopError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    ch = (payload.channel or "").strip().lower()
    session = _get_channel_session(db, payload.token, ch)
    table, room = _resolve_location(db, ch, payload.location_token)
    if payload.name:
        session.guest_name = payload.name.strip()[:120]
    if payload.phone:
        session.guest_phone = payload.phone.strip()[:40]
    try:
        if ch == oq.CHANNEL_TABLE:
            assert table is not None
            sale = oq.finalize_table_qr_order(db, session, table)
            msg = f"تم إرسال الطلب إلى طاولة {table.name_ar}. سيصل للكاشير والمطبخ."
        elif ch == oq.CHANNEL_ROOM:
            assert room is not None
            sale = oq.finalize_room_qr_order(db, session, room)
            msg = f"تم قيد الطلب على حساب شقة {room.number}."
        else:
            raise HTTPException(status_code=400, detail="قناة غير صالحة.")
        db.commit()
    except oq.OrderQrError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "sale_id": int(sale.id),
        "confirmation_message": msg,
        "confirmation_parts": [msg],
        "order_phase": "submitted",
    }


# ── Admin QR sheet ───────────────────────────────────────────────────────────


@admin_router.get("", response_class=HTMLResponse)
def admin_qr_sheet(request: Request, db: DBSession, _: User = Depends(_perm)):
    oq.seed_dining_tables_to(db, 20)
    oq.ensure_all_qr_tokens(db)
    db.commit()
    base = _base_from_db(db, request)
    menu_url = oq.menu_browse_url(base)
    tables = list(
        db.scalars(
            select(DiningTable).order_by(DiningTable.sort_order, DiningTable.id)
        ).all()
    )
    rooms = list(
        db.scalars(select(HotelRoom).order_by(HotelRoom.number)).all()
    )
    table_cards = []
    for t in tables:
        tok = oq.ensure_table_qr_token(db, t)
        url = oq.table_order_url(base, tok)
        table_cards.append(
            {
                "id": t.id,
                "label": f"طاولة {t.name_ar}",
                "active": bool(t.is_active),
                "url": url,
                "qr": qr_data_uri(url),
            }
        )
    room_cards = []
    for r in rooms:
        tok = oq.ensure_room_qr_token(db, r)
        url = oq.room_order_url(base, tok)
        room_cards.append(
            {
                "id": r.id,
                "label": f"شقة {r.number}",
                "active": bool(r.is_active),
                "url": url,
                "qr": qr_data_uri(url),
            }
        )
    db.commit()
    return templates.TemplateResponse(
        "admin_order_qr.html",
        {
            "request": request,
            "tables": table_cards,
            "rooms": room_cards,
            "base_url": base,
            "menu_url": menu_url,
            "menu_qr": qr_data_uri(menu_url, scale=7),
            "table_count": len(tables),
            "room_count": len(rooms),
            "active_tables": sum(1 for t in tables if t.is_active),
            "active_rooms": sum(1 for r in rooms if r.is_active),
        },
    )


@admin_router.get("/menu.png")
def admin_menu_qr_png(request: Request, db: DBSession, _: User = Depends(_perm)):
    base = _base_from_db(db, request)
    url = oq.menu_browse_url(base)
    return Response(
        content=qr_png_bytes(url, scale=10),
        media_type="image/png",
        headers={"Content-Disposition": 'attachment; filename="menu_browse_qr.png"'},
    )


@admin_router.get("/download.zip")
def admin_qr_zip(request: Request, db: DBSession, _: User = Depends(_perm)):
    oq.ensure_all_qr_tokens(db)
    db.commit()
    base = _base_from_db(db, request)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        menu_url = oq.menu_browse_url(base)
        zf.writestr("menu_browse.png", qr_png_bytes(menu_url, scale=10))
        zf.writestr("menu_browse.txt", f"{menu_url}\n")
        for t in db.scalars(
            select(DiningTable).order_by(DiningTable.sort_order, DiningTable.id)
        ).all():
            tok = oq.ensure_table_qr_token(db, t)
            url = oq.table_order_url(base, tok)
            name = f"tables/table_{t.name_ar}.png".replace(" ", "_")
            zf.writestr(name, qr_png_bytes(url, scale=8))
            zf.writestr(
                f"tables/table_{t.name_ar}.txt".replace(" ", "_"),
                f"{url}\n",
            )
        for r in db.scalars(select(HotelRoom).order_by(HotelRoom.number)).all():
            tok = oq.ensure_room_qr_token(db, r)
            url = oq.room_order_url(base, tok)
            name = f"rooms/room_{r.number}.png".replace(" ", "_")
            zf.writestr(name, qr_png_bytes(url, scale=8))
            zf.writestr(f"rooms/room_{r.number}.txt".replace(" ", "_"), f"{url}\n")
    db.commit()
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="order_qr_codes.zip"'},
    )

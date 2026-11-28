"""مسارات المغسلة — جلسة البيع + إدارة الأصناف."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.deps import DBSession, require_any_permission, require_permission
from app.jinja_env import templates
from modules.authz.kiosk import is_laundry_kiosk_user, requires_laundry_pin
from modules.authz.models import User
from modules.authz.permissions import HOTEL_CHARGE, HOTEL_ROOMS_MANAGE
from modules.authz.service import user_has_permission
from modules.hotel.laundry_service import (
    LaundryError,
    charge_laundry_to_room,
    delete_laundry_item,
    laundry_items_for_pos,
    laundry_status_counts,
    list_laundry_items,
    list_laundry_orders,
    save_laundry_icon,
    save_laundry_item,
    seed_default_laundry_items,
    set_laundry_item_active,
    set_laundry_order_status,
    transfer_laundry_invoice,
    void_laundry_invoice,
)
from modules.hotel.laundry_models import (
    LAUNDRY_STATUS_LABELS,
    LAUNDRY_STATUS_RECEIVED,
    LAUNDRY_STATUSES,
)
from modules.hotel.laundry_session import (
    LaundrySessionError,
    authenticate_laundry_employee_pin,
    clear_laundry_operator_session,
    require_laundry_operator_session,
    session_laundry_employee_id,
    session_laundry_operator_name,
    set_laundry_operator_session,
)
from modules.hotel.service import list_occupied_rooms_for_pos
from modules.hr.service import get_employee
laundry_router = APIRouter(prefix="/laundry", tags=["laundry"])
laundry_admin_router = APIRouter(prefix="/admin/hotel/laundry", tags=["laundry-admin"])

_STATIC_ROOT = Path(__file__).resolve().parents[2] / "app" / "static"

LAUNDRY_POS = "laundry:pos"
LAUNDRY_MANAGE = "laundry:manage"


def _can_laundry_pos(user: User) -> bool:
    return user_has_permission(user, LAUNDRY_POS) or user_has_permission(
        user, HOTEL_CHARGE
    )


def _can_laundry_manage(user: User) -> bool:
    return user_has_permission(user, LAUNDRY_MANAGE) or user_has_permission(
        user, HOTEL_ROOMS_MANAGE
    )


@laundry_router.get("/pin", response_class=HTMLResponse)
def laundry_pin_page(
    request: Request,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
):
    if not requires_laundry_pin(user):
        return RedirectResponse("/laundry", status_code=302)
    if session_laundry_employee_id(request) is not None:
        return RedirectResponse("/laundry", status_code=302)
    err = request.query_params.get("err") or request.query_params.get("e")
    if err == "csrf":
        err = "انتهت صلاحية النموذج — أدخل الرقم السري مرة أخرى."
    return templates.TemplateResponse(
        "hotel/laundry_pin.html",
        {
            "request": request,
            "error": err,
            "closed": request.query_params.get("closed"),
        },
    )


@laundry_router.post("/pin/verify", response_class=HTMLResponse)
def laundry_pin_verify(
    request: Request,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
    pin: str = Form(...),
):
    if not requires_laundry_pin(user):
        return RedirectResponse("/laundry", status_code=302)
    try:
        emp = authenticate_laundry_employee_pin(db, user, pin)
        set_laundry_operator_session(request, emp)
        db.commit()
    except LaundrySessionError as exc:
        db.rollback()
        return RedirectResponse("/laundry/pin?err=" + quote(str(exc)), status_code=302)
    return RedirectResponse("/laundry", status_code=302)


@laundry_router.post("/pin/logout", response_class=HTMLResponse)
def laundry_pin_logout(
    request: Request,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
):
    clear_laundry_operator_session(request)
    if is_laundry_kiosk_user(user):
        return RedirectResponse("/laundry/pin?closed=1", status_code=302)
    return RedirectResponse("/laundry", status_code=302)


@laundry_router.get("", response_class=HTMLResponse)
@laundry_router.get("/", response_class=HTMLResponse)
def laundry_pos_page(
    request: Request,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
):
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return blocked

    try:
        seed_default_laundry_items(db)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()

    rooms = list_occupied_rooms_for_pos(db)
    items = laundry_items_for_pos(db)
    selected_room_id: int | None = None
    raw_room = (request.query_params.get("room_id") or "").strip()
    if raw_room.isdigit():
        rid = int(raw_room)
        if any(int(r.id) == rid for r in rooms):
            selected_room_id = rid
    back_url = _safe_laundry_back(request.query_params.get("back"))
    operator_name = session_laundry_operator_name(request)
    emp_id = session_laundry_employee_id(request)
    if not operator_name and emp_id:
        emp = get_employee(db, emp_id)
        if emp is not None:
            operator_name = emp.full_name_ar

    tab = (request.query_params.get("tab") or "new").strip().lower()
    if tab not in ("new", "orders"):
        tab = "new"
    status_filter = (request.query_params.get("status") or LAUNDRY_STATUS_RECEIVED).strip().upper()
    if status_filter not in LAUNDRY_STATUSES:
        status_filter = LAUNDRY_STATUS_RECEIVED
    laundry_orders = []
    status_counts: dict[str, int] = {s: 0 for s in LAUNDRY_STATUSES}
    try:
        laundry_orders = list_laundry_orders(db, status=status_filter, limit=80)
        status_counts = laundry_status_counts(db)
    except Exception:  # noqa: BLE001
        laundry_orders = []

    return templates.TemplateResponse(
        "hotel/laundry_pos.html",
        {
            "request": request,
            "rooms": rooms,
            "items": items,
            "items_json": json.dumps(items, ensure_ascii=False),
            "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
            "sale_id": request.query_params.get("sale_id"),
            "can_manage": _can_laundry_manage(user) and not is_laundry_kiosk_user(user),
            "selected_room_id": selected_room_id,
            "back_url": back_url if not is_laundry_kiosk_user(user) else None,
            "requires_pin": requires_laundry_pin(user),
            "operator_name": operator_name,
            "is_laundry_kiosk": is_laundry_kiosk_user(user),
            "active_tab": tab,
            "orders_status": status_filter,
            "orders_status_label": LAUNDRY_STATUS_LABELS.get(
                status_filter, LAUNDRY_STATUS_LABELS[LAUNDRY_STATUS_RECEIVED]
            ),
            "laundry_orders": laundry_orders,
            "laundry_status_counts": status_counts,
            "laundry_statuses": [
                {"key": s, "label": LAUNDRY_STATUS_LABELS[s]} for s in LAUNDRY_STATUSES
            ],
        },
    )


def _safe_laundry_back(raw: str | None) -> str | None:
    """Allow only relative paths back to hotel booking / laundry pages."""
    path = (raw or "").strip()
    if not path.startswith("/") or path.startswith("//"):
        return None
    if "://" in path or "\n" in path or "\r" in path:
        return None
    path = path.split("#", 1)[0][:240]
    if path.startswith("/admin/hotel/bookings/") or path in (
        "/admin/hotel/dashboard",
        "/laundry",
        "/laundry/",
    ):
        return path
    return None


@laundry_router.post("/charge")
def laundry_charge(
    request: Request,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
    room_id: str = Form(...),
    cart_json: str = Form(""),
    note: str = Form(""),
    back: str = Form(""),
):
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return blocked

    back_url = _safe_laundry_back(back)
    if is_laundry_kiosk_user(user):
        back_url = None

    def _fail(msg: str) -> RedirectResponse:
        q = "error=" + quote(msg)
        if back_url:
            sep = "&" if "?" in back_url else "?"
            return RedirectResponse(f"{back_url}{sep}{q}", status_code=302)
        return RedirectResponse(f"/laundry?{q}", status_code=302)

    try:
        rid = int(room_id)
    except (TypeError, ValueError):
        return _fail("اختر الشقة أولاً.")
    try:
        raw = json.loads(cart_json or "[]")
        if not isinstance(raw, list):
            raise ValueError("bad cart")
    except (json.JSONDecodeError, ValueError):
        return _fail("السلة فارغة أو غير صالحة.")

    op_name = session_laundry_operator_name(request) or ""
    note_s = (note or "").strip()
    if op_name:
        tag = f"عامل: {op_name}"
        note_s = f"{note_s} — {tag}" if note_s else tag

    try:
        sale = charge_laundry_to_room(
            db,
            room_id=rid,
            lines=raw,
            user_id=user.id,
            note=note_s,
            actor_employee_id=session_laundry_employee_id(request),
            actor_name=op_name or None,
        )
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return _fail(str(exc))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return _fail(f"تعذّر حفظ الطلب: {exc}")
    if back_url:
        sep = "&" if "?" in back_url else "?"
        return RedirectResponse(
            f"{back_url}{sep}saved=laundry&sale_id={sale.id}",
            status_code=302,
        )
    return RedirectResponse(
        f"/laundry?tab=orders&status={LAUNDRY_STATUS_RECEIVED}&saved=1&sale_id={sale.id}",
        status_code=302,
    )


@laundry_router.post("/orders/{service_id}/status")
def laundry_order_set_status(
    request: Request,
    service_id: int,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
    status: str = Form(...),
):
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return blocked
    st = (status or "").strip().upper()
    # بعد التحديث نعرض تبويب الحالة الجديدة حتى يظهر الطلب هناك فوراً
    back = f"/laundry?tab=orders&status={quote(st)}"
    try:
        set_laundry_order_status(db, int(service_id), status=st)
        db.commit()
    except LaundryError as exc:
        db.rollback()
        sep = "&" if "?" in back else "?"
        return RedirectResponse(f"{back}{sep}error={quote(str(exc))}", status_code=302)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        sep = "&" if "?" in back else "?"
        return RedirectResponse(
            f"{back}{sep}error={quote(f'تعذّر تحديث الحالة: {exc}')}",
            status_code=302,
        )
    return RedirectResponse(back, status_code=302)


@laundry_router.post("/orders/{service_id}/transfer")
def laundry_order_transfer(
    request: Request,
    service_id: int,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
    target_room_id: str = Form(...),
    reason: str = Form(""),
    status: str = Form(""),
):
    """نقل فاتورة مغسلة إلى شقة أخرى مسكّنة."""
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return blocked
    st = (status or "").strip().upper()
    if st not in LAUNDRY_STATUSES:
        st = LAUNDRY_STATUS_RECEIVED
    back = f"/laundry?tab=orders&status={quote(st)}"

    def _fail(msg: str) -> RedirectResponse:
        sep = "&" if "?" in back else "?"
        return RedirectResponse(f"{back}{sep}error={quote(msg)}", status_code=302)

    try:
        rid = int(target_room_id)
    except (TypeError, ValueError):
        return _fail("اختر الشقة الهدف.")

    op_name = session_laundry_operator_name(request) or ""
    try:
        transfer_laundry_invoice(
            db,
            int(service_id),
            target_room_id=rid,
            user_id=user.id,
            reason=reason,
            actor_employee_id=session_laundry_employee_id(request),
            actor_name=op_name or None,
        )
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return _fail(str(exc))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return _fail(f"تعذّر النقل: {exc}")
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back}{sep}saved=transferred", status_code=302)


@laundry_router.post("/orders/{service_id}/void")
def laundry_order_void(
    request: Request,
    service_id: int,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
    reason: str = Form(...),
    status: str = Form(""),
):
    """حذف فاتورة مغسلة من حساب الشقة."""
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return blocked
    st = (status or "").strip().upper()
    if st not in LAUNDRY_STATUSES:
        st = LAUNDRY_STATUS_RECEIVED
    back = f"/laundry?tab=orders&status={quote(st)}"

    def _fail(msg: str) -> RedirectResponse:
        sep = "&" if "?" in back else "?"
        return RedirectResponse(f"{back}{sep}error={quote(msg)}", status_code=302)

    op_name = session_laundry_operator_name(request) or ""
    try:
        void_laundry_invoice(
            db,
            int(service_id),
            reason=reason,
            user_id=user.id,
            actor_employee_id=session_laundry_employee_id(request),
            actor_name=op_name or None,
        )
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return _fail(str(exc))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return _fail(f"تعذّر الحذف: {exc}")
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back}{sep}saved=voided", status_code=302)


@laundry_router.post("/activity")
async def laundry_activity_log(
    request: Request,
    db: DBSession,
    user: User = Depends(require_any_permission(LAUNDRY_POS, HOTEL_CHARGE, LAUNDRY_MANAGE)),
):
    """تسجيل حي خفيف لحركات سلة المغسلة (إضافة/حذف/كمية)."""
    blocked = require_laundry_operator_session(request, db, user)
    if blocked is not None:
        return JSONResponse({"ok": False, "error": "pin_required"}, status_code=401)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}

    action = (body.get("action") or "").strip()
    if action not in ("line_add", "line_remove", "qty_change"):
        return JSONResponse({"ok": False, "error": "bad_action"}, status_code=400)

    item_name = (body.get("name") or body.get("item_name") or "").strip() or "صنف"
    option_label = (body.get("option_label") or body.get("option") or "").strip()
    qty = body.get("quantity")
    old_qty = body.get("old_quantity")
    room_id = body.get("room_id")
    item_id = body.get("item_id")

    if action == "line_add":
        summary = f"إضافة «{item_name}»"
        if option_label:
            summary += f" ({option_label})"
        if qty is not None:
            summary += f" × {qty}"
    elif action == "line_remove":
        summary = f"حذف «{item_name}»"
        if option_label:
            summary += f" ({option_label})"
    else:
        summary = f"كمية «{item_name}»: {old_qty or '?'} → {qty or '?'}"

    emp_id = session_laundry_employee_id(request)
    op_name = session_laundry_operator_name(request)

    try:
        from modules.session_activity.models import DOMAIN_LAUNDRY
        from modules.session_activity.service import log_session_event

        log_session_event(
            db,
            domain=DOMAIN_LAUNDRY,
            action=action,
            summary_ar=summary[:400],
            shift_id=None,
            actor_user_id=user.id,
            actor_employee_id=emp_id,
            actor_name=op_name,
            entity_type="laundry_cart",
            entity_id=int(item_id) if str(item_id or "").isdigit() else None,
            before={"qty": old_qty} if old_qty is not None else None,
            after={
                "name": item_name,
                "option": option_label,
                "qty": qty,
                "item_id": item_id,
            },
            meta={"room_id": room_id} if room_id is not None else None,
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        return JSONResponse({"ok": False}, status_code=500)

    return JSONResponse({"ok": True})


@laundry_admin_router.get("", response_class=HTMLResponse)
@laundry_admin_router.get("/", response_class=HTMLResponse)
def laundry_admin_page(
    request: Request,
    db: DBSession,
    user: User = Depends(require_permission(LAUNDRY_MANAGE)),
):
    try:
        seed_default_laundry_items(db)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    from modules.hotel.laundry_service import item_enabled_options, laundry_icon_public_url

    catalog = list_laundry_items(db, only_active=False)
    rows = []
    for s in catalog:
        rows.append(
            {
                "item": s,
                "options": item_enabled_options(s),
                "icon_url": laundry_icon_public_url(s.icon_filename),
            }
        )
    return templates.TemplateResponse(
        "hotel/laundry_admin.html",
        {
            "request": request,
            "rows": rows,
            "saved": request.query_params.get("saved"),
            "error": request.query_params.get("error"),
            "can_pos": _can_laundry_pos(user),
        },
    )


@laundry_admin_router.post("/save")
async def laundry_admin_save(
    request: Request,
    db: DBSession,
    _: User = Depends(require_permission(LAUNDRY_MANAGE)),
    item_id: str = Form(""),
    name_ar: str = Form(...),
    price_wash: str = Form(""),
    price_press: str = Form(""),
    price_wash_press: str = Form(""),
    price_wash_express: str = Form(""),
    price_press_express: str = Form(""),
    price_wash_press_express: str = Form(""),
    sort_order: str = Form("0"),
    is_active: str = Form(""),
    clear_icon: str = Form(""),
    icon: UploadFile | None = File(None),
):
    try:
        iid = int(item_id) if str(item_id).strip() else None
    except (TypeError, ValueError):
        iid = None
    icon_filename = None
    try:
        if icon is not None and (icon.filename or "").strip():
            icon_filename = save_laundry_icon(icon, _STATIC_ROOT)
        save_laundry_item(
            db,
            name_ar=name_ar,
            price_wash=price_wash or None,
            price_press=price_press or None,
            price_wash_press=price_wash_press or None,
            price_wash_express=price_wash_express or None,
            price_press_express=price_press_express or None,
            price_wash_press_express=price_wash_press_express or None,
            item_id=iid,
            sort_order=int(sort_order or 0),
            is_active=is_active in ("1", "on", "true", "yes") if iid else True,
            icon_filename=icon_filename,
            clear_icon=clear_icon in ("1", "on", "true", "yes"),
        )
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/hotel/laundry?error=" + quote(str(exc)), status_code=302
        )
    except ValueError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/hotel/laundry?error=" + quote(str(exc)), status_code=302
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return RedirectResponse(
            "/admin/hotel/laundry?error=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/hotel/laundry?saved=1", status_code=302)


@laundry_admin_router.post("/{item_id}/toggle")
def laundry_admin_toggle(
    item_id: int,
    db: DBSession,
    _: User = Depends(require_permission(LAUNDRY_MANAGE)),
    active: str = Form("1"),
):
    try:
        set_laundry_item_active(
            db, item_id, active=active in ("1", "on", "true", "yes")
        )
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/hotel/laundry?error=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/hotel/laundry?saved=toggle", status_code=302)


@laundry_admin_router.post("/{item_id}/delete")
def laundry_admin_delete(
    item_id: int,
    db: DBSession,
    _: User = Depends(require_permission(LAUNDRY_MANAGE)),
):
    try:
        delete_laundry_item(db, item_id)
        db.commit()
    except LaundryError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/hotel/laundry?error=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/hotel/laundry?saved=deleted", status_code=302)

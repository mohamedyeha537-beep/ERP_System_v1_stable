"""واجهة مخزن مستلزمات الفندق وخصم الاستهلاك."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.deps import DBSession, require_any_permission, require_module
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import (
    CATALOG_WRITE,
    HOTEL_HOUSEKEEPING,
    INVENTORY_ADJUST,
    INVENTORY_VIEW,
    LAUNDRY_MANAGE,
    PURCHASE_INVOICES_MANAGE,
    PURCHASES_MANAGE,
)
from modules.hotel.supply_service import (
    HotelSupplyError,
    create_hotel_supply_product,
    ensure_hotel_warehouse,
    hotel_supply_unit_choices,
    issue_hotel_consumption,
    list_hotel_supply_stock,
    list_recent_issues,
    update_hotel_supply_product,
)
from modules.platform.module_registry import HOTEL_BOOKING

supplies_router = APIRouter(prefix="/admin/hotel", tags=["hotel-supplies"])
_mod = require_module(HOTEL_BOOKING)
_supplies = require_any_permission(
    HOTEL_HOUSEKEEPING,
    INVENTORY_VIEW,
    INVENTORY_ADJUST,
    LAUNDRY_MANAGE,
    PURCHASES_MANAGE,
    PURCHASE_INVOICES_MANAGE,
    CATALOG_WRITE,
)
_supplies_write = require_any_permission(
    HOTEL_HOUSEKEEPING,
    INVENTORY_ADJUST,
    LAUNDRY_MANAGE,
    PURCHASES_MANAGE,
)
_supplies_product_write = require_any_permission(
    HOTEL_HOUSEKEEPING,
    INVENTORY_ADJUST,
    LAUNDRY_MANAGE,
    PURCHASES_MANAGE,
    PURCHASE_INVOICES_MANAGE,
    CATALOG_WRITE,
)


def _qty_form(raw: str | None) -> Decimal:
    try:
        return Decimal(str(raw or "0").strip() or "0")
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _redirect(ok: str | None = None, error: str | None = None) -> RedirectResponse:
    if error:
        return RedirectResponse(
            f"/admin/hotel/supplies?error={quote(error)}", status_code=302
        )
    return RedirectResponse(
        f"/admin/hotel/supplies?saved={quote(ok or '1')}", status_code=302
    )


@supplies_router.get(
    "/supplies",
    response_class=HTMLResponse,
    dependencies=[Depends(_mod)],
)
def hotel_supplies_page(
    request: Request,
    db: DBSession,
    _: User = Depends(_supplies),
    saved: str | None = Query(None),
    error: str | None = Query(None),
):
    hotel = ensure_hotel_warehouse(db)
    stock = list_hotel_supply_stock(db)
    issues = list_recent_issues(db)
    return templates.TemplateResponse(
        "hotel/supplies.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "stock_rows": stock,
            "issues": issues,
            "unit_choices": hotel_supply_unit_choices(db),
            "saved": saved,
            "error": error,
        },
    )


@supplies_router.post("/supplies/products", dependencies=[Depends(_mod)])
def hotel_supplies_add_product(
    db: DBSession,
    _: User = Depends(_supplies_product_write),
    name_ar: str = Form(""),
    unit: str = Form("قطعة"),
):
    try:
        create_hotel_supply_product(db, name_ar=name_ar, unit=unit)
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(error=str(exc))
    return _redirect("product")


@supplies_router.post("/supplies/products/{product_id}/edit", dependencies=[Depends(_mod)])
def hotel_supplies_edit_product(
    product_id: int,
    db: DBSession,
    _: User = Depends(_supplies_product_write),
    name_ar: str = Form(""),
    unit: str = Form("قطعة"),
):
    try:
        update_hotel_supply_product(
            db, product_id, name_ar=name_ar, unit=unit
        )
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(error=str(exc))
    return _redirect("product_edit")


@supplies_router.post("/supplies/issue", dependencies=[Depends(_mod)])
async def hotel_supplies_issue(
    request: Request,
    db: DBSession,
    user: User = Depends(_supplies_write),
):
    form = await request.form()
    note = str(form.get("note") or "")
    lines: list[dict] = []
    product_ids = form.getlist("product_id")
    quantities = form.getlist("quantity")
    for pid, qty in zip(product_ids, quantities):
        lines.append({"product_id": pid, "quantity": _qty_form(str(qty))})
    try:
        issue_hotel_consumption(db, lines=lines, note=note, user_id=user.id)
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(error=str(exc))
    return _redirect("issue")

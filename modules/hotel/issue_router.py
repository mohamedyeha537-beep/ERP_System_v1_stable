"""واجهة أذونات صرف مستلزمات الفندق — مستند خصم مثل فاتورة الشراء."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.datetime_local import now_local, parse_store_local_dt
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
    delete_hotel_supply_issue,
    edit_hotel_supply_issue,
    ensure_hotel_warehouse,
    get_hotel_supply_issue,
    issue_hotel_consumption,
    list_hotel_issue_products,
    list_hotel_supply_issues,
)
from modules.platform.module_registry import HOTEL_BOOKING

hotel_issues_router = APIRouter(prefix="/admin/hotel/issues", tags=["hotel-issues"])
_mod = require_module(HOTEL_BOOKING)
_view = require_any_permission(
    HOTEL_HOUSEKEEPING,
    INVENTORY_VIEW,
    INVENTORY_ADJUST,
    LAUNDRY_MANAGE,
    PURCHASES_MANAGE,
    PURCHASE_INVOICES_MANAGE,
    CATALOG_WRITE,
)
_write = require_any_permission(
    HOTEL_HOUSEKEEPING,
    INVENTORY_ADJUST,
    LAUNDRY_MANAGE,
    PURCHASES_MANAGE,
    PURCHASE_INVOICES_MANAGE,
)
_BASE = "/admin/hotel/issues"


def _redirect(path: str, *, error: str | None = None, saved: str | None = None):
    if error:
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{sep}error={quote(error)}", status_code=302)
    if saved:
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{sep}saved={quote(saved)}", status_code=302)
    return RedirectResponse(path, status_code=302)


def _parse_lines(form) -> list[dict]:
    lines: list[dict] = []
    for raw_pid, raw_qty in zip(form.getlist("product_id"), form.getlist("quantity")):
        if not str(raw_pid or "").strip():
            continue
        lines.append({"product_id": raw_pid, "quantity": raw_qty})
    if not lines:
        raise HotelSupplyError("أضف بنداً واحداً على الأقل لإذن الصرف.")
    return lines


@hotel_issues_router.get("", response_class=HTMLResponse, dependencies=[Depends(_mod)])
def hotel_issues_list(
    request: Request,
    db: DBSession,
    _: User = Depends(_view),
    error: str | None = Query(None),
    saved: str | None = Query(None),
):
    hotel = ensure_hotel_warehouse(db)
    issues = list_hotel_supply_issues(db)
    return templates.TemplateResponse(
        "hotel/issues_list.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "issues": issues,
            "error": error,
            "saved": saved,
        },
    )


@hotel_issues_router.get(
    "/new", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_issues_new_page(
    request: Request,
    db: DBSession,
    _: User = Depends(_write),
    error: str | None = Query(None),
):
    hotel = ensure_hotel_warehouse(db)
    return templates.TemplateResponse(
        "hotel/issue_form.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "products": list_hotel_issue_products(db),
            "issue": None,
            "lines": [],
            "error": error,
            "today": now_local().strftime("%Y-%m-%dT%H:%M"),
            "form_action": f"{_BASE}/new",
            "page_title": "إذن صرف فندق جديد",
        },
    )


@hotel_issues_router.post("/new", dependencies=[Depends(_mod)])
async def hotel_issues_create(
    request: Request,
    db: DBSession,
    user: User = Depends(_write),
):
    form = await request.form()
    try:
        issue = issue_hotel_consumption(
            db,
            lines=_parse_lines(form),
            note=str(form.get("note") or ""),
            issued_to=str(form.get("issued_to") or ""),
            created_at=parse_store_local_dt(str(form.get("issue_date") or "")),
            user_id=user.id,
        )
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(f"{_BASE}/new", error=str(exc))
    return _redirect(f"{_BASE}/{issue.id}", saved="1")


@hotel_issues_router.get(
    "/{iid}", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_issue_detail(
    request: Request,
    iid: int,
    db: DBSession,
    _: User = Depends(_view),
    error: str | None = Query(None),
    saved: str | None = Query(None),
):
    try:
        issue = get_hotel_supply_issue(db, iid)
    except HotelSupplyError:
        return _redirect(_BASE, error="إذن الصرف غير موجود.")
    return templates.TemplateResponse(
        "hotel/issue_detail.html",
        {
            "request": request,
            "issue": issue,
            "error": error,
            "saved": saved,
        },
    )


@hotel_issues_router.get(
    "/{iid}/edit", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_issue_edit_page(
    request: Request,
    iid: int,
    db: DBSession,
    _: User = Depends(_write),
    error: str | None = Query(None),
):
    try:
        issue = get_hotel_supply_issue(db, iid)
    except HotelSupplyError as exc:
        return _redirect(_BASE, error=str(exc))
    extra_ids = {int(ln.product_id) for ln in issue.lines if ln.product_id}
    hotel = ensure_hotel_warehouse(db)
    return templates.TemplateResponse(
        "hotel/issue_form.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "products": list_hotel_issue_products(db, extra_product_ids=extra_ids),
            "issue": issue,
            "lines": list(issue.lines),
            "error": error,
            "today": now_local().strftime("%Y-%m-%dT%H:%M"),
            "form_action": f"{_BASE}/{issue.id}/edit",
            "page_title": f"تعديل إذن صرف #{issue.id}",
        },
    )


@hotel_issues_router.post("/{iid}/edit", dependencies=[Depends(_mod)])
async def hotel_issue_edit(
    request: Request,
    iid: int,
    db: DBSession,
    user: User = Depends(_write),
):
    form = await request.form()
    try:
        edit_hotel_supply_issue(
            db,
            issue_id=iid,
            lines=_parse_lines(form),
            note=str(form.get("note") or ""),
            issued_to=str(form.get("issued_to") or ""),
            created_at=parse_store_local_dt(str(form.get("issue_date") or "")),
            user_id=user.id,
        )
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(f"{_BASE}/{iid}/edit", error=str(exc))
    return _redirect(f"{_BASE}/{iid}", saved="edit")


@hotel_issues_router.post("/{iid}/delete", dependencies=[Depends(_mod)])
async def hotel_issue_delete(
    request: Request,
    iid: int,
    db: DBSession,
    user: User = Depends(_write),
):
    form = await request.form()
    _ = form
    try:
        delete_hotel_supply_issue(db, issue_id=iid, user_id=user.id)
        db.commit()
    except HotelSupplyError as exc:
        db.rollback()
        return _redirect(f"{_BASE}/{iid}", error=str(exc))
    return _redirect(_BASE, saved="deleted")

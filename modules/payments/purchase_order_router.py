"""واجهة أوامر الشراء والاستلام."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from app.deps import DBSession, require_any_permission, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE
from modules.catalog.models import Product
from modules.inventory.service import list_warehouses
from modules.payments.purchase_order_models import PurchaseOrderStatus
from modules.payments.purchase_order_service import (
    PoLineIn,
    PurchaseOrderError,
    cancel_purchase_order,
    create_purchase_order,
    get_purchase_order,
    issue_purchase_order,
    list_purchase_orders,
    receive_purchase_order,
)
from modules.payments.service import list_payment_methods_for_purchase_term

router = APIRouter(prefix="/admin/purchase-orders", tags=["purchase-orders"])
_po_perm = require_any_permission(PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE)
_po_manage = require_permission(PURCHASES_MANAGE)


@router.get("", response_class=HTMLResponse)
def po_list(
    request: Request,
    db: DBSession,
    _: User = Depends(_po_perm),
    status: str = Query(""),
):
    st = None
    raw = (status or "").strip().upper()
    if raw:
        try:
            st = PurchaseOrderStatus(raw)
        except ValueError:
            st = None
    orders = list_purchase_orders(db, status=st, limit=150)
    return templates.TemplateResponse(
        "admin_purchase_orders.html",
        {
            "request": request,
            "orders": orders,
            "filter_status": raw,
            "saved": request.query_params.get("saved"),
            "error": request.query_params.get("error"),
            "statuses": [s.value for s in PurchaseOrderStatus],
        },
    )


@router.get("/new", response_class=HTMLResponse)
def po_new_page(
    request: Request,
    db: DBSession,
    _: User = Depends(_po_perm),
):
    products = list(
        db.scalars(
            select(Product)
            .where(Product.is_active.is_(True))
            .order_by(Product.name_ar)
            .limit(500)
        ).all()
    )
    return templates.TemplateResponse(
        "admin_purchase_order_new.html",
        {
            "request": request,
            "warehouses": list_warehouses(db),
            "products": products,
            "error": request.query_params.get("error"),
        },
    )


@router.post("/new", response_class=HTMLResponse)
def po_create(
    request: Request,
    db: DBSession,
    user: User = Depends(_po_perm),
    supplier: str = Form(...),
    warehouse_id: str = Form(...),
    supplier_phone: str = Form(""),
    note: str = Form(""),
    product_id: list[str] = Form(default=[]),
    quantity: list[str] = Form(default=[]),
    unit_cost: list[str] = Form(default=[]),
):
    lines: list[PoLineIn] = []
    for i, pid_s in enumerate(product_id):
        if not (pid_s or "").strip().isdigit():
            continue
        try:
            qty = Decimal((quantity[i] if i < len(quantity) else "0") or "0")
            cost = Decimal((unit_cost[i] if i < len(unit_cost) else "0") or "0")
        except (InvalidOperation, IndexError):
            continue
        if qty <= 0:
            continue
        lines.append(
            PoLineIn(
                product_id=int(pid_s),
                qty_ordered=qty,
                unit_cost_est=cost,
            )
        )
    try:
        order = create_purchase_order(
            db,
            supplier=supplier,
            warehouse_id=int(warehouse_id),
            lines=lines,
            user_id=user.id,
            supplier_phone=supplier_phone,
            note=note,
        )
        db.commit()
    except (PurchaseOrderError, ValueError, InvalidOperation) as e:
        db.rollback()
        return RedirectResponse(
            f"/admin/purchase-orders/new?error={quote(str(e))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/purchase-orders/{order.id}?saved=created",
        status_code=302,
    )


@router.get("/{order_id}", response_class=HTMLResponse)
def po_detail(
    request: Request,
    order_id: int,
    db: DBSession,
    _: User = Depends(_po_perm),
):
    order = get_purchase_order(db, order_id)
    if order is None:
        return RedirectResponse("/admin/purchase-orders", status_code=302)
    pay_methods = list_payment_methods_for_purchase_term(db, only_active=True)
    return templates.TemplateResponse(
        "admin_purchase_order_detail.html",
        {
            "request": request,
            "order": order,
            "pay_methods": pay_methods,
            "saved": request.query_params.get("saved"),
            "error": request.query_params.get("error"),
            "can_receive": order.status.value in ("ISSUED", "PARTIAL"),
            "can_issue": order.status.value == "DRAFT",
            "can_cancel": order.status.value in ("DRAFT", "ISSUED"),
        },
    )


@router.post("/{order_id}/issue", response_class=HTMLResponse)
def po_issue(
    order_id: int,
    db: DBSession,
    user: User = Depends(_po_perm),
):
    try:
        issue_purchase_order(db, order_id, user_id=user.id)
        db.commit()
    except PurchaseOrderError as e:
        db.rollback()
        return RedirectResponse(
            f"/admin/purchase-orders/{order_id}?error={quote(str(e))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/purchase-orders/{order_id}?saved=issued",
        status_code=302,
    )


@router.post("/{order_id}/cancel", response_class=HTMLResponse)
def po_cancel(
    order_id: int,
    db: DBSession,
    user: User = Depends(_po_manage),
):
    try:
        cancel_purchase_order(db, order_id, user_id=user.id)
        db.commit()
    except PurchaseOrderError as e:
        db.rollback()
        return RedirectResponse(
            f"/admin/purchase-orders/{order_id}?error={quote(str(e))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/purchase-orders/{order_id}?saved=cancelled",
        status_code=302,
    )


@router.post("/{order_id}/receive", response_class=HTMLResponse)
async def po_receive(
    request: Request,
    order_id: int,
    db: DBSession,
    user: User = Depends(_po_perm),
):
    form = await request.form()
    try:
        payment_method_id = int(str(form.get("payment_method_id") or "0"))
    except ValueError:
        return RedirectResponse(
            f"/admin/purchase-orders/{order_id}?error={quote('اختر محفظة الدفع')}",
            status_code=302,
        )
    receipts: list[tuple[int, Decimal, Decimal]] = []
    for key in form.keys():
        k = str(key)
        if not k.startswith("recv_qty_"):
            continue
        lid_s = k.removeprefix("recv_qty_")
        if not lid_s.isdigit():
            continue
        try:
            qty = Decimal(str(form.get(k) or "0"))
            cost = Decimal(str(form.get(f"recv_cost_{lid_s}") or "0"))
        except InvalidOperation:
            continue
        if qty > 0:
            receipts.append((int(lid_s), qty, cost))
    try:
        purchase = receive_purchase_order(
            db,
            order_id,
            receipts=receipts,
            payment_method_id=payment_method_id,
            user_id=user.id,
            supplier_invoice_ref=str(form.get("supplier_invoice_ref") or ""),
            note=str(form.get("note") or ""),
        )
        db.commit()
    except PurchaseOrderError as e:
        db.rollback()
        return RedirectResponse(
            f"/admin/purchase-orders/{order_id}?error={quote(str(e))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/purchases/{purchase.id}?saved=po_receive",
        status_code=302,
    )

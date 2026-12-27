"""واجهة فواتير مشتريات مستلزمات الفندق."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.datetime_local import now_local
from app.deps import DBSession, require_any_permission, require_module
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE
from modules.catalog.uploads import (
    is_uploaded_file,
    save_purchase_bank_payment_receipt,
    save_purchase_invoice_image,
)
from modules.hotel.purchase_service import (
    HotelPurchaseError,
    create_hotel_purchase,
    delete_hotel_purchase,
    edit_hotel_purchase,
    get_hotel_purchase,
    list_hotel_purchase_products,
    list_hotel_purchases,
)
from modules.hotel.supply_service import ensure_hotel_warehouse
from modules.payments.models import (
    PaymentMethod,
    PaymentMethodKind,
    Purchase,
    PurchasePayment,
)
from modules.payments.service import (
    InventoryPurchaseLineIn,
    PaymentsError,
    is_supplier_credit_payment_method,
    list_payment_methods_for_purchase_pay,
    list_payment_methods_for_purchase_term,
    list_payment_methods_for_purchase_term_custody,
    purchase_outstanding,
    purchase_user_limited_to_custody,
    record_purchase_payment,
    sum_purchase_payments,
)
from modules.platform.business_domain import BusinessDomain
from modules.platform.module_registry import HOTEL_BOOKING

hotel_purchases_router = APIRouter(
    prefix="/admin/hotel/purchases", tags=["hotel-purchases"]
)
_mod = require_module(HOTEL_BOOKING)
_perm = require_any_permission(PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE)
_STATIC = Path(__file__).resolve().parents[2] / "app" / "static"
_BASE = "/admin/hotel/purchases"


def _unlink_static_relative(static_root: Path, relative: str | None) -> None:
    if not relative:
        return
    try:
        fp = (static_root / relative).resolve()
        root = static_root.resolve()
        if root in fp.parents or fp == root:
            if fp.is_file():
                fp.unlink()
    except OSError:
        pass


def _parse_datetime_local(raw: str) -> datetime | None:
    if not (raw or "").strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _term_methods(db, user: User):
    if purchase_user_limited_to_custody(user):
        return list_payment_methods_for_purchase_term_custody(
            db, only_active=True, domain=BusinessDomain.HOTEL
        )
    return list_payment_methods_for_purchase_term(
        db, only_active=True, domain=BusinessDomain.HOTEL
    )


def _pay_methods(db, user: User):
    methods = list_payment_methods_for_purchase_pay(
        db,
        only_active=True,
        custody_only=purchase_user_limited_to_custody(user),
    )
    from modules.platform.business_domain import payment_method_visible_for_domain

    return [
        m
        for m in methods
        if payment_method_visible_for_domain(
            getattr(m, "business_domain", None),
            filter_domain=BusinessDomain.HOTEL,
            pm_name=getattr(m, "name_ar", None),
        )
    ]


def _parse_lines(form) -> list[InventoryPurchaseLineIn]:
    product_ids = form.getlist("product_id")
    qtys = form.getlist("quantity")
    costs = form.getlist("unit_cost")
    lines: list[InventoryPurchaseLineIn] = []
    for raw_pid, raw_qty, raw_cost in zip(product_ids, qtys, costs):
        if not (raw_pid or "").strip():
            continue
        try:
            pid = int(raw_pid)
            qty = Decimal((raw_qty or "0").strip() or "0")
            cost = Decimal((raw_cost or "0").strip() or "0")
        except (InvalidOperation, ValueError) as exc:
            raise HotelPurchaseError("بيانات بند غير صالحة.") from exc
        if qty <= 0:
            continue
        lines.append(
            InventoryPurchaseLineIn(product_id=pid, quantity=qty, unit_cost=cost)
        )
    if not lines:
        raise HotelPurchaseError("أضف بنداً واحداً على الأقل.")
    return lines


def _redirect(path: str, *, error: str | None = None, saved: str | None = None):
    if error:
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{sep}error={quote(error)}", status_code=302)
    if saved:
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{sep}saved={quote(saved)}", status_code=302)
    return RedirectResponse(path, status_code=302)


@hotel_purchases_router.get("", response_class=HTMLResponse, dependencies=[Depends(_mod)])
def hotel_purchases_list(
    request: Request,
    db: DBSession,
    _: User = Depends(_perm),
    error: str | None = Query(None),
    saved: str | None = Query(None),
):
    from modules.payables.service import build_inventory_purchase_list_views

    hotel = ensure_hotel_warehouse(db)
    items = list_hotel_purchases(db)
    rows, summary = build_inventory_purchase_list_views(db, items)
    return templates.TemplateResponse(
        "hotel/purchases_list.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "rows": rows,
            "summary": summary,
            "error": error,
            "saved": saved,
        },
    )


@hotel_purchases_router.get(
    "/new", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_purchases_new_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_perm),
    error: str | None = Query(None),
):
    hotel = ensure_hotel_warehouse(db)
    return templates.TemplateResponse(
        "hotel/purchase_form.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "methods": _term_methods(db, user),
            "products": list_hotel_purchase_products(db),
            "purchase": None,
            "lines": [],
            "error": error,
            "today": now_local().strftime("%Y-%m-%dT%H:%M"),
            "form_action": f"{_BASE}/new",
            "page_title": "فاتورة شراء فندق جديدة",
        },
    )


@hotel_purchases_router.post("/new", dependencies=[Depends(_mod)])
async def hotel_purchases_create(
    request: Request,
    db: DBSession,
    user: User = Depends(_perm),
):
    form = await request.form()
    invoice_image_filename: str | None = None
    payment_proof_image_filename: str | None = None
    try:
        pm_id = int((form.get("payment_method_id") or "").strip())
    except (TypeError, ValueError):
        return _redirect(f"{_BASE}/new", error="أسلوب الدفع غير صالح.")

    pm = db.get(PaymentMethod, pm_id)
    inv_upload = form.get("invoice_image")
    if is_uploaded_file(inv_upload):
        try:
            invoice_image_filename = save_purchase_invoice_image(inv_upload, _STATIC)
        except ValueError as exc:
            return _redirect(f"{_BASE}/new", error=str(exc))

    proof_upload = form.get("payment_proof_image")
    if is_uploaded_file(proof_upload):
        if pm is None or pm.kind != PaymentMethodKind.BANK:
            _unlink_static_relative(_STATIC, invoice_image_filename)
            return _redirect(
                f"{_BASE}/new",
                error="إيصال إثبات الدفع يُرفق فقط عند اختيار محفظة من نوع مصرف.",
            )
        try:
            payment_proof_image_filename = save_purchase_bank_payment_receipt(
                proof_upload, _STATIC
            )
        except ValueError as exc:
            _unlink_static_relative(_STATIC, invoice_image_filename)
            return _redirect(f"{_BASE}/new", error=str(exc))

    pay_now_amount: Decimal | None = None
    pay_now_method_id: int | None = None
    pay_now_raw = (form.get("pay_now_amount") or "").strip()
    if pay_now_raw:
        try:
            pay_now_amount = Decimal(pay_now_raw)
        except InvalidOperation:
            pay_now_amount = None
    pay_now_pm_raw = (form.get("pay_now_method_id") or "").strip()
    if pay_now_pm_raw:
        try:
            pay_now_method_id = int(pay_now_pm_raw)
        except ValueError:
            pay_now_method_id = None

    try:
        lines = _parse_lines(form)
        purchase = create_hotel_purchase(
            db,
            payment_method_id=pm_id,
            supplier=(form.get("supplier") or "").strip() or None,
            supplier_phone=(form.get("supplier_phone") or "").strip() or None,
            note=(form.get("note") or "").strip() or None,
            lines=lines,
            user_id=user.id,
            created_at=_parse_datetime_local(str(form.get("purchase_date") or "")),
            supplier_invoice_ref=(form.get("supplier_invoice_ref") or "").strip()
            or None,
            invoice_image_filename=invoice_image_filename,
            payment_proof_image_filename=payment_proof_image_filename,
            pay_now_amount=pay_now_amount,
            pay_now_method_id=pay_now_method_id,
            purchase_custody_only=purchase_user_limited_to_custody(user),
        )
        db.commit()
    except HotelPurchaseError as exc:
        db.rollback()
        _unlink_static_relative(_STATIC, invoice_image_filename)
        _unlink_static_relative(_STATIC, payment_proof_image_filename)
        return _redirect(f"{_BASE}/new", error=str(exc))

    money_out = pm is not None and (
        not is_supplier_credit_payment_method(pm)
        or (pay_now_amount is not None and pay_now_amount > 0)
    )
    if money_out:
        return RedirectResponse(
            f"/admin/purchases/{purchase.id}/voucher?autoprint=1",
            status_code=302,
        )
    return _redirect(_BASE, saved="1")


@hotel_purchases_router.get(
    "/{pid}", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_purchase_detail(
    request: Request,
    pid: int,
    db: DBSession,
    user: User = Depends(_perm),
    error: str | None = Query(None),
    saved: str | None = Query(None),
):
    try:
        get_hotel_purchase(db, pid)
    except HotelPurchaseError:
        return _redirect(_BASE, error="فاتورة مشتريات الفندق غير موجودة.")
    purchase = db.execute(
        select(Purchase)
        .where(Purchase.id == pid)
        .options(
            selectinload(Purchase.lines),
            selectinload(Purchase.method),
            selectinload(Purchase.warehouse),
            selectinload(Purchase.payments).selectinload(PurchasePayment.method),
        )
    ).scalar_one()
    products = {
        p.id: p
        for p in list_hotel_purchase_products(
            db,
            extra_product_ids={
                int(ln.product_id) for ln in purchase.lines if ln.product_id
            },
        )
    }
    return templates.TemplateResponse(
        "hotel/purchase_detail.html",
        {
            "request": request,
            "purchase": purchase,
            "products_by_id": products,
            "paid_total": sum_purchase_payments(db, purchase.id),
            "outstanding": purchase_outstanding(db, purchase),
            "pay_methods": _pay_methods(db, user),
            "error": error,
            "saved": saved,
        },
    )


@hotel_purchases_router.get(
    "/{pid}/edit", response_class=HTMLResponse, dependencies=[Depends(_mod)]
)
def hotel_purchase_edit_page(
    request: Request,
    pid: int,
    db: DBSession,
    user: User = Depends(_perm),
    error: str | None = Query(None),
):
    try:
        purchase = get_hotel_purchase(db, pid)
    except HotelPurchaseError as exc:
        return _redirect(_BASE, error=str(exc))
    extra_ids = {int(ln.product_id) for ln in purchase.lines if ln.product_id}
    hotel = ensure_hotel_warehouse(db)
    return templates.TemplateResponse(
        "hotel/purchase_form.html",
        {
            "request": request,
            "hotel_warehouse": hotel,
            "methods": _term_methods(db, user),
            "products": list_hotel_purchase_products(db, extra_product_ids=extra_ids),
            "purchase": purchase,
            "lines": list(purchase.lines or []),
            "error": error,
            "today": now_local().strftime("%Y-%m-%dT%H:%M"),
            "form_action": f"{_BASE}/{pid}/edit",
            "page_title": f"تعديل فاتورة شراء فندق #{pid}",
        },
    )


@hotel_purchases_router.post("/{pid}/edit", dependencies=[Depends(_mod)])
async def hotel_purchase_edit_save(
    request: Request,
    pid: int,
    db: DBSession,
    user: User = Depends(_perm),
):
    form = await request.form()
    try:
        pm_id = int((form.get("payment_method_id") or "").strip())
    except (TypeError, ValueError):
        return _redirect(f"{_BASE}/{pid}/edit", error="أسلوب الدفع غير صالح.")

    invoice_image_filename: str | None = None
    inv_upload = form.get("invoice_image")
    if is_uploaded_file(inv_upload):
        try:
            invoice_image_filename = save_purchase_invoice_image(inv_upload, _STATIC)
        except ValueError as exc:
            return _redirect(f"{_BASE}/{pid}/edit", error=str(exc))

    try:
        purchase = get_hotel_purchase(db, pid)
        old_image = purchase.invoice_image_filename
        lines = _parse_lines(form)
        edit_hotel_purchase(
            db,
            purchase_id=pid,
            payment_method_id=pm_id,
            supplier=(form.get("supplier") or "").strip() or None,
            supplier_phone=(form.get("supplier_phone") or "").strip() or None,
            note=(form.get("note") or "").strip() or None,
            lines=lines,
            user_id=user.id,
            created_at=_parse_datetime_local(str(form.get("purchase_date") or "")),
            supplier_invoice_ref=(form.get("supplier_invoice_ref") or "").strip()
            or None,
            invoice_image_filename=invoice_image_filename,
            remove_invoice_image=(form.get("remove_invoice_image") or "").strip()
            == "on",
        )
        db.commit()
    except HotelPurchaseError as exc:
        db.rollback()
        _unlink_static_relative(_STATIC, invoice_image_filename)
        return _redirect(f"{_BASE}/{pid}/edit", error=str(exc))

    if (form.get("remove_invoice_image") or "").strip() == "on" and old_image:
        _unlink_static_relative(_STATIC, old_image)
    elif invoice_image_filename and old_image:
        _unlink_static_relative(_STATIC, old_image)
    return _redirect(f"{_BASE}/{pid}", saved="edit")


@hotel_purchases_router.post("/{pid}/delete", dependencies=[Depends(_mod)])
def hotel_purchase_delete(
    pid: int,
    db: DBSession,
    user: User = Depends(_perm),
):
    try:
        delete_hotel_purchase(db, purchase_id=pid, user_id=user.id)
        db.commit()
    except HotelPurchaseError as exc:
        db.rollback()
        return _redirect(_BASE, error=str(exc))
    return _redirect(_BASE, saved="deleted")


@hotel_purchases_router.post("/{pid}/pay", dependencies=[Depends(_mod)])
async def hotel_purchase_pay(
    request: Request,
    pid: int,
    db: DBSession,
    user: User = Depends(_perm),
):
    form = await request.form()
    try:
        get_hotel_purchase(db, pid)
        pm_id = int((form.get("payment_method_id") or "").strip())
        amount = Decimal((form.get("amount") or "0").strip())
    except (HotelPurchaseError, ValueError, InvalidOperation):
        return _redirect(f"{_BASE}/{pid}", error="بيانات الدفع غير صالحة.")
    proof_filename: str | None = None
    proof_upload = form.get("payment_proof_image")
    if is_uploaded_file(proof_upload):
        try:
            proof_filename = save_purchase_bank_payment_receipt(proof_upload, _STATIC)
        except ValueError as exc:
            return _redirect(f"{_BASE}/{pid}", error=str(exc))
    try:
        record_purchase_payment(
            db,
            purchase_id=pid,
            payment_method_id=pm_id,
            amount=amount,
            user_id=user.id,
            note=(form.get("note") or "").strip() or None,
            payment_proof_image_filename=proof_filename,
            purchase_custody_only=purchase_user_limited_to_custody(user),
        )
        db.commit()
    except PaymentsError as exc:
        db.rollback()
        return _redirect(f"{_BASE}/{pid}", error=str(exc))
    return RedirectResponse(
        f"/admin/purchases/{pid}/voucher?autoprint=1",
        status_code=302,
    )

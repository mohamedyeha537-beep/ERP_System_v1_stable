from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from app.deps import DBSession, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import SALES_EDIT_INVOICE
from modules.hotel.models import HotelRoom
from modules.inventory.service import InsufficientStock
from modules.payments.service import list_pos_sale_payment_methods
from modules.refunds.service import search_completed_sales
from modules.sales.invoice_edit import (
    InvoiceEditError,
    apply_invoice_money_discount,
    edit_completed_invoice,
    get_editable_sale,
)
from modules.sales.order_policy import user_can_apply_invoice_money_discount

router = APIRouter(prefix="/sales/invoices", tags=["sales-invoices"])
_edit_perm = require_permission(SALES_EDIT_INVOICE)


def _parse_decimal(raw: str | None) -> Decimal | None:
    try:
        text = str(raw or "").strip()
        if not text:
            return None
        return Decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        return None


def _parse_int(raw: str | None) -> int | None:
    text = str(raw or "").strip()
    if not text or not text.isdigit():
        return None
    val = int(text)
    return val if val > 0 else None


@router.get("", response_class=HTMLResponse)
def invoice_edit_index(
    request: Request,
    db: DBSession,
    user: User = Depends(_edit_perm),
    q: str = Query(""),
):
    sales = search_completed_sales(db, q=q, limit=100) if q.strip() else []
    return templates.TemplateResponse(
        "sales_invoice_edit_index.html",
        {
            "request": request,
            "sales": sales,
            "q": q,
            "user": user,
            "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
        },
    )


@router.get("/{sale_id}/edit", response_class=HTMLResponse)
def invoice_edit_form(
    request: Request,
    sale_id: int,
    db: DBSession,
    user: User = Depends(_edit_perm),
):
    try:
        modal = get_editable_sale(db, sale_id)
    except InvoiceEditError as exc:
        return RedirectResponse(f"/sales/invoices?error={exc}", status_code=302)
    return templates.TemplateResponse(
        "sales_invoice_edit.html",
        {
            "request": request,
            "modal": modal,
            "user": user,
            "payment_methods": list_pos_sale_payment_methods(
                db, only_active=True, user=user
            ),
            "hotel_rooms": list(
                db.scalars(
                    select(HotelRoom)
                    .where(HotelRoom.is_active.is_(True))
                    .order_by(HotelRoom.number, HotelRoom.name_ar)
                ).all()
            ),
            "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
            "can_apply_invoice_discount": user_can_apply_invoice_money_discount(
                user, db
            ),
        },
    )


@router.post("/{sale_id}/discount-otp/request", response_class=HTMLResponse)
async def invoice_discount_otp_request(
    request: Request,
    sale_id: int,
    db: DBSession,
    user: User = Depends(_edit_perm),
):
    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_DISCOUNT,
        SupervisorOtpError,
        request_refund_otp,
        stash_pos_discount_pending,
    )

    if not user_can_apply_invoice_money_discount(user, db):
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote("خصم الفاتورة غير مفعّل أو ليست لديك صلاحية طلبه."),
            status_code=302,
        )
    form = await request.form()
    amount = _parse_decimal(
        str(form.get("discount_amount_otp") or form.get("discount_amount") or "")
    )
    if amount is None or amount <= 0:
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote("أدخل مبلغ خصم صالحاً قبل طلب الرمز.")
            + "#invoice-money-discount",
            status_code=302,
        )
    amount = amount.quantize(Decimal("0.001"))
    stash_pos_discount_pending(
        request.session,
        sale_id=int(sale_id),
        discount_amount=str(amount),
    )
    try:
        result = request_refund_otp(
            db,
            purpose=PURPOSE_POS_DISCOUNT,
            domain=BusinessDomain.RESTAURANT,
            ref_type="sale",
            ref_id=int(sale_id),
            ref_label=f"خصم فاتورة مطعم #{sale_id} بمبلغ {amount} د.ل",
            requested_by_user_id=getattr(user, "id", None),
        )
    except SupervisorOtpError as exc:
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote(str(exc))
            + "#invoice-money-discount",
            status_code=302,
        )
    msg = (
        f"أُرسل رمز الموافقة لواتساب المشرف ({result.get('sent_to') or 1}). "
        "أدخل الرمز ثم طبّق الخصم."
    )
    return RedirectResponse(
        f"/sales/invoices/{sale_id}/edit?saved="
        + quote(msg)
        + "#invoice-money-discount",
        status_code=302,
    )


@router.post("/{sale_id}/apply-discount", response_class=HTMLResponse)
async def invoice_apply_discount(
    request: Request,
    sale_id: int,
    db: DBSession,
    user: User = Depends(_edit_perm),
):
    from modules.sales.invoice_discount_auth import (
        InvoiceDiscountAuthError,
        authorize_invoice_money_discount,
        consume_invoice_money_discount_otp,
    )

    if not user_can_apply_invoice_money_discount(user, db):
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote("خصم الفاتورة غير مفعّل أو ليست لديك صلاحية طلبه."),
            status_code=302,
        )
    form = await request.form()
    amount = _parse_decimal(str(form.get("discount_amount") or ""))
    reason = str(form.get("discount_reason") or "").strip() or None
    otp = "".join(ch for ch in str(form.get("discount_otp") or "") if ch.isdigit())
    pin = "".join(ch for ch in str(form.get("supervisor_pin") or "") if ch.isdigit())
    if amount is None or amount <= 0:
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote("أدخل مبلغ خصم صالحاً أكبر من صفر."),
            status_code=302,
        )
    try:
        supervisor = authorize_invoice_money_discount(
            db,
            sale_id=int(sale_id),
            discount_amount=amount,
            supervisor_pin=pin,
            discount_otp=otp,
            session=request.session,
        )
        apply_invoice_money_discount(
            db,
            sale_id=sale_id,
            discount_amount=amount,
            user_id=user.id,
            reason=reason,
        )
        if supervisor is None:
            consume_invoice_money_discount_otp(
                db,
                sale_id=int(sale_id),
                discount_otp=otp,
                session=request.session,
            )
        db.commit()
    except InsufficientStock as exc:
        db.rollback()
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error={quote(str(exc))}",
            status_code=302,
        )
    except (InvoiceDiscountAuthError, InvoiceEditError) as exc:
        db.rollback()
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error="
            + quote(str(exc))
            + "#invoice-money-discount",
            status_code=302,
        )
    return RedirectResponse(
        f"/sales/invoices/{sale_id}/edit?saved=1",
        status_code=302,
    )


@router.post("/{sale_id}/edit", response_class=HTMLResponse)
async def invoice_edit_save(
    request: Request,
    sale_id: int,
    db: DBSession,
    user: User = Depends(_edit_perm),
):
    form = await request.form()
    updates: dict[int, tuple[Decimal, Decimal]] = {}
    for key in form.keys():
        sk = str(key)
        if not sk.startswith("qty_"):
            continue
        line_id_raw = sk.replace("qty_", "", 1)
        if not line_id_raw.isdigit():
            continue
        line_id = int(line_id_raw)
        qty = _parse_decimal(str(form.get(sk)))
        price = _parse_decimal(str(form.get(f"price_{line_id}")))
        if qty is None or price is None:
            return RedirectResponse(
                f"/sales/invoices/{sale_id}/edit?error=كمية أو سعر غير صالح.",
                status_code=302,
            )
        updates[line_id] = (qty, price)

    settlement_type = str(form.get("settlement_type") or "keep").strip() or "keep"
    payment_method_id = _parse_int(str(form.get("payment_method_id") or ""))
    room_id = _parse_int(str(form.get("room_id") or ""))
    if settlement_type == "keep" and room_id is not None:
        settlement_type = "room"

    reason = str(form.get("reason") or "").strip() or None
    settlement_note = str(form.get("settlement_note") or "").strip() or None
    # إن غيّر التسوية وكتب الملاحظة فقط دون «سبب التعديل» — اعتبر الملاحظة هي السبب
    if not reason and settlement_note and settlement_type not in ("", "keep"):
        reason = settlement_note

    try:
        edit_completed_invoice(
            db,
            sale_id=sale_id,
            line_updates=updates,
            user_id=user.id,
            reason=reason,
            settlement_type=settlement_type,
            payment_method_id=payment_method_id,
            room_id=room_id,
            guest_name=str(form.get("guest_name") or "").strip() or None,
            settlement_note=settlement_note,
        )
        db.commit()
    except InsufficientStock as exc:
        db.rollback()
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error={exc}",
            status_code=302,
        )
    except InvoiceEditError as exc:
        db.rollback()
        return RedirectResponse(
            f"/sales/invoices/{sale_id}/edit?error={exc}",
            status_code=302,
        )

    return RedirectResponse(
        f"/sales/invoices/{sale_id}/edit?saved=1",
        status_code=302,
    )

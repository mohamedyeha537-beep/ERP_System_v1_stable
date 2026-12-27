"""شحن محفظة العميل من الاستقبال أو ملف العميل — بدون حجز."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.deps import DBSession, require_any_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import (
    CUSTOMERS_MANAGE,
    CUSTOMERS_VIEW,
    HOTEL_BOOKING_CREATE,
    HOTEL_BOOKING_MANAGE,
    HOTEL_BOOKING_VIEW,
)
from modules.authz.service import user_has_permission
from modules.customers.service import (
    CustomersError,
    get_customer,
    list_customers,
    list_wallet_archive_periods,
    list_wallet_transactions_page,
)
from modules.customers.wallet_topup import (
    resolve_or_create_wallet_customer,
    topup_customer_wallet_with_receipt,
)
from modules.hotel.shift_session import enforce_hotel_shift_session
from modules.payments.service import list_hotel_reception_collection_methods

router = APIRouter(tags=["wallet-topup"])

_desk = require_any_permission(
    HOTEL_BOOKING_CREATE,
    HOTEL_BOOKING_MANAGE,
    CUSTOMERS_MANAGE,
)
_view_desk = require_any_permission(
    HOTEL_BOOKING_VIEW,
    HOTEL_BOOKING_CREATE,
    HOTEL_BOOKING_MANAGE,
    CUSTOMERS_VIEW,
    CUSTOMERS_MANAGE,
)


def _form_str(form, key: str, default: str = "") -> str:
    val = form.get(key, default)
    if val is None:
        return default
    return str(val)


def _can_topup(user: User) -> bool:
    return (
        user_has_permission(user, HOTEL_BOOKING_CREATE)
        or user_has_permission(user, HOTEL_BOOKING_MANAGE)
        or user_has_permission(user, CUSTOMERS_MANAGE)
    )


def _is_admin(user: User) -> bool:
    from modules.platform.business_domain import is_system_admin

    return is_system_admin(user)


def _parse_page(raw: str | int | None) -> int:
    try:
        return max(1, int(raw or 1))
    except (TypeError, ValueError):
        return 1


def _wallet_history_ctx(
    db: DBSession,
    customer_id: int,
    *,
    page: int = 1,
    period: str = "recent",
) -> dict:
    history = list_wallet_transactions_page(
        db,
        int(customer_id),
        page=page,
        page_size=25,
        period=period or "recent",
    )
    return {
        "recent_txns": history["items"],
        "wallet_history": history,
        "wallet_periods": list_wallet_archive_periods(db, int(customer_id)),
    }


@router.get("/admin/hotel/wallet-topup", response_class=HTMLResponse)
def hotel_wallet_topup_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_view_desk),
    q: str = "",
    customer_id: int | None = None,
    page: int = 1,
    period: str = "recent",
    tab: str = "INDIVIDUAL",
):
    enforce_hotel_shift_session(request, db, user)
    methods = list_hotel_reception_collection_methods(db)
    selected = get_customer(db, int(customer_id)) if customer_id else None
    if selected is not None and not selected.is_active:
        selected = None
    history_ctx: dict = {
        "recent_txns": [],
        "wallet_history": None,
        "wallet_periods": [],
    }
    if selected is not None:
        history_ctx = _wallet_history_ctx(
            db,
            int(selected.id),
            page=_parse_page(page),
            period=period or "recent",
        )
    can_topup = _can_topup(user)
    party_tab = (tab or "INDIVIDUAL").strip().upper()
    if party_tab not in ("INDIVIDUAL", "COMPANY"):
        party_tab = "INDIVIDUAL"
    if selected is not None:
        from modules.customers.models import CustomerType

        party_tab = (
            "COMPANY"
            if selected.customer_type == CustomerType.COMPANY
            else "INDIVIDUAL"
        )
    return templates.TemplateResponse(
        "hotel/wallet_topup.html",
        {
            "request": request,
            "methods": methods,
            "selected": selected,
            "matches": [],
            "q": (q or "").strip(),
            "party_tab": party_tab,
            "can_topup": can_topup,
            "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
            "txn_id": request.query_params.get("txn"),
            "active": "wallet_topup",
            "from_customer_admin": False,
            "fixed_customer": bool(selected and customer_id),
            **history_ctx,
        },
    )


@router.get("/admin/hotel/wallet-topup/lookup")
def hotel_wallet_topup_lookup(
    request: Request,
    db: DBSession,
    user: User = Depends(_view_desk),
    q: str = Query(""),
    guest_type: str = Query("INDIVIDUAL"),
):
    """قائمة أفراد/شركات لشحن المحفظة — بحث أو تصفّح عند فتح الحقل."""
    from modules.customers.account_balance import (
        balance_to_dict,
        customer_money_balance,
        lookup_booking_customers,
    )

    enforce_hotel_shift_session(request, db, user)
    gt = (guest_type or "INDIVIDUAL").strip().upper()
    if gt not in ("INDIVIDUAL", "COMPANY"):
        gt = "INDIVIDUAL"
    text = (q or "").strip()
    results: list[dict] = []
    if len(text) >= 2:
        for bal in lookup_booking_customers(db, q=text, guest_type=gt, limit=20):
            if not bal.customer_id:
                continue
            if (bal.customer_type or "").upper() != gt:
                continue
            results.append(balance_to_dict(bal))
    else:
        rows = list_customers(
            db, only_active=True, customer_type=gt, search=text or None, limit=40
        )
        if gt == "COMPANY":
            rows = sorted(
                rows,
                key=lambda c: (
                    (c.company_name or c.name or "").strip().casefold(),
                    int(c.id),
                ),
            )
        else:
            rows = sorted(
                rows,
                key=lambda c: ((c.name or "").strip().casefold(), int(c.id)),
            )
        for cust in rows[:25]:
            results.append(balance_to_dict(customer_money_balance(db, cust)))
    return JSONResponse(
        {"ok": True, "results": results},
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@router.post("/admin/hotel/wallet-topup", response_class=HTMLResponse)
async def hotel_wallet_topup_submit(
    request: Request,
    db: DBSession,
    user: User = Depends(_desk),
):
    enforce_hotel_shift_session(request, db, user)
    form = await request.form()
    try:
        cid_raw = _form_str(form, "customer_id")
        customer = resolve_or_create_wallet_customer(
            db,
            customer_id=int(cid_raw) if cid_raw.isdigit() else None,
            phone=_form_str(form, "phone"),
            name=_form_str(form, "name"),
            customer_type=_form_str(form, "customer_type", "INDIVIDUAL"),
            company_name=_form_str(form, "company_name"),
        )
        amt = Decimal(_form_str(form, "amount", "0") or "0")
        pm_raw = _form_str(form, "payment_method_id")
        if not pm_raw.isdigit():
            raise CustomersError("اختر وسيلة القبض (كاش أو مصرف).")
        from starlette.datastructures import UploadFile as SUF

        proof = form.get("bank_transfer_proof")
        proof_upload = proof if isinstance(proof, SUF) else None
        _c, txn, _tf = topup_customer_wallet_with_receipt(
            db,
            customer_id=int(customer.id),
            amount=amt,
            payment_method_id=int(pm_raw),
            user_id=user.id,
            note=_form_str(form, "note"),
            proof_upload=proof_upload,
            bank_ref=_form_str(form, "bank_ref"),
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        back = _form_str(form, "next") or "/admin/hotel/wallet-topup"
        sep = "&" if "?" in back else "?"
        return RedirectResponse(
            f"{back}{sep}error={quote(str(exc))}",
            status_code=302,
        )
    next_url = _form_str(form, "next")
    if next_url.startswith("/admin/customers/"):
        return RedirectResponse(
            f"{next_url.split('?')[0]}?saved=wallet_topup&txn={txn.id}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/hotel/wallet-topup?customer_id={customer.id}"
        f"&saved=1&txn={txn.id}",
        status_code=302,
    )


@router.get("/admin/customers/{cid}/wallet-topup", response_class=HTMLResponse)
def customer_wallet_topup_page(
    request: Request,
    cid: int,
    db: DBSession,
    user: User = Depends(_desk),
    page: int = 1,
    period: str = "recent",
):
    customer = get_customer(db, cid)
    if customer is None:
        return RedirectResponse("/admin/customers?error=العميل غير موجود", status_code=302)
    methods = list_hotel_reception_collection_methods(db)
    history_ctx = _wallet_history_ctx(
        db, cid, page=_parse_page(page), period=period or "recent"
    )
    return templates.TemplateResponse(
        "hotel/wallet_topup.html",
        {
            "request": request,
            "methods": methods,
            "selected": customer,
            "matches": [],
            "q": "",
            "can_topup": True,
            "error": request.query_params.get("error"),
            "saved": request.query_params.get("saved"),
            "txn_id": request.query_params.get("txn"),
            "active": "wallet_topup",
            "from_customer_admin": True,
            "fixed_customer": True,
            **history_ctx,
        },
    )


@router.post("/admin/customers/{cid}/wallet-topup", response_class=HTMLResponse)
async def customer_wallet_topup_submit(
    request: Request,
    cid: int,
    db: DBSession,
    user: User = Depends(_desk),
):
    """شحن من ملف العميل — بدون اشتراط جلسة استقبال (للأدمن)."""
    form = await request.form()
    try:
        customer = get_customer(db, cid)
        if customer is None or not customer.is_active:
            raise CustomersError("العميل غير موجود.")
        amt = Decimal(_form_str(form, "amount", "0") or "0")
        pm_raw = _form_str(form, "payment_method_id")
        if not pm_raw.isdigit():
            raise CustomersError("اختر وسيلة القبض (كاش أو مصرف).")
        from starlette.datastructures import UploadFile as SUF

        proof = form.get("bank_transfer_proof")
        proof_upload = proof if isinstance(proof, SUF) else None
        _c, txn, _tf = topup_customer_wallet_with_receipt(
            db,
            customer_id=int(cid),
            amount=amt,
            payment_method_id=int(pm_raw),
            user_id=user.id,
            note=_form_str(form, "note"),
            proof_upload=proof_upload,
            bank_ref=_form_str(form, "bank_ref"),
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        return RedirectResponse(
            f"/admin/customers/{cid}/wallet-topup?error={quote(str(exc))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/customers/{cid}?saved=wallet_topup&txn={txn.id}",
        status_code=302,
    )


@router.get("/admin/hotel/wallet-credits", response_class=HTMLResponse)
def hotel_wallet_credits_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_view_desk),
    customer_id: int | None = None,
    error: str = "",
    saved: str = "",
):
    from modules.customers.wallet_credits import wallet_credits_summary

    rows, total, count = wallet_credits_summary(db)
    methods = list_hotel_reception_collection_methods(db, only_active=True, user=user)
    recent_payouts = []
    if _is_admin(user):
        from modules.customers.wallet_payout_cancel import list_recent_wallet_payouts

        recent_payouts = list_recent_wallet_payouts(db, limit=25)
    return templates.TemplateResponse(
        "hotel/wallet_credits.html",
        {
            "request": request,
            "credit_rows": rows,
            "credit_total": total,
            "credit_count": count,
            "methods": methods,
            "can_payout": _can_topup(user),
            "can_write_off": _is_admin(user),
            "can_cancel_wallet_payout": _is_admin(user),
            "recent_wallet_payouts": recent_payouts,
            "focus_customer_id": customer_id,
            "error": error,
            "saved": saved,
            "can_migrate_booking_credits": _is_admin(user),
        },
    )


@router.post("/admin/hotel/wallet-credits/migrate-booking-overpay", response_class=HTMLResponse)
def hotel_migrate_booking_overpay_to_wallet(
    db: DBSession,
    user: User = Depends(_desk),
):
    """ترحيل كل فوائض الحجوزات (رصيد حجز) إلى المحفظة — سياسة المحفظة فقط."""
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="مدير النظام فقط.")
    from modules.hotel.booking_service import migrate_all_booking_overpay_to_wallets

    try:
        result = migrate_all_booking_overpay_to_wallets(
            db, user_id=getattr(user, "id", None)
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return RedirectResponse(
            f"/admin/hotel/wallet-credits?error={quote(str(exc)[:200])}",
            status_code=302,
        )
    moved = result.get("moved", 0)
    n = result.get("bookings", 0)
    return RedirectResponse(
        f"/admin/hotel/wallet-credits?saved=migrated&moved={moved}&n={n}",
        status_code=302,
    )


@router.post("/admin/hotel/wallet-credits/{cid}/payout", response_class=HTMLResponse)
async def hotel_wallet_credit_payout(
    request: Request,
    cid: int,
    db: DBSession,
    user: User = Depends(_desk),
):
    from modules.customers.wallet_credits import payout_customer_wallet_with_receipt
    from starlette.datastructures import UploadFile as SUF

    enforce_hotel_shift_session(request, db, user)
    form = await request.form()
    try:
        amt = Decimal(_form_str(form, "amount", "0") or "0")
        pm_raw = _form_str(form, "payment_method_id")
        if not pm_raw.isdigit():
            raise CustomersError("اختر وسيلة الصرف (كاش أو مصرف).")
        proof = form.get("bank_transfer_proof")
        proof_upload = proof if isinstance(proof, SUF) else None
        payout_customer_wallet_with_receipt(
            db,
            customer_id=int(cid),
            amount=amt,
            payment_method_id=int(pm_raw),
            user_id=user.id,
            note=_form_str(form, "note"),
            proof_upload=proof_upload,
            bank_ref=_form_str(form, "bank_ref"),
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        return RedirectResponse(
            f"/admin/hotel/wallet-credits?customer_id={cid}&error={quote(str(exc))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/hotel/wallet-credits?saved=1",
        status_code=302,
    )


@router.post("/admin/hotel/wallet-credits/{cid}/request-treasury", response_class=HTMLResponse)
async def hotel_wallet_credit_request_treasury(
    request: Request,
    cid: int,
    db: DBSession,
    user: User = Depends(_desk),
):
    from modules.customers.wallet_refund_requests import create_wallet_refund_request

    enforce_hotel_shift_session(request, db, user)
    form = await request.form()
    try:
        amt = Decimal(_form_str(form, "amount", "0") or "0")
        create_wallet_refund_request(
            db,
            customer_id=int(cid),
            amount=amt,
            note=_form_str(form, "note"),
            user_id=user.id,
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        return RedirectResponse(
            f"/admin/hotel/wallet-credits?customer_id={cid}&error={quote(str(exc))}",
            status_code=302,
        )
    return RedirectResponse(
        f"/admin/hotel/wallet-credits?customer_id={cid}&saved=treasury_request",
        status_code=302,
    )


@router.post("/admin/hotel/wallet-credits/{cid}/write-off", response_class=HTMLResponse)
async def hotel_wallet_credit_write_off(
    request: Request,
    cid: int,
    db: DBSession,
    user: User = Depends(_desk),
):
    """تسوية رصيد محفظة دون صرف ودون أي أثر على الخزينة — مدير النظام فقط."""
    if not _is_admin(user):
        raise HTTPException(
            status_code=403,
            detail="تسوية الرصيد دون حركة خزينة متاحة لمدير النظام فقط.",
        )
    from modules.customers.wallet_credits import write_off_wallet_credit

    form = await request.form()
    try:
        amt = Decimal(_form_str(form, "amount", "0") or "0")
        write_off_wallet_credit(
            db,
            customer_id=int(cid),
            amount=amt,
            reason=_form_str(form, "reason") or _form_str(form, "note"),
            user_id=user.id,
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        return RedirectResponse(
            f"/admin/hotel/wallet-credits?customer_id={cid}&error={quote(str(exc))}",
            status_code=302,
        )
    return RedirectResponse(
        "/admin/hotel/wallet-credits?saved=write_off",
        status_code=302,
    )


def _safe_wallet_payout_next(raw: str) -> str:
    nxt = (raw or "").strip() or "/admin/hotel/wallet-credits"
    if nxt.startswith("/admin/") and "://" not in nxt and "\\" not in nxt:
        return nxt
    return "/admin/hotel/wallet-credits"


@router.post("/admin/hotel/wallet-payouts/{purchase_id}/cancel", response_class=HTMLResponse)
async def hotel_wallet_payout_cancel(
    request: Request,
    purchase_id: int,
    db: DBSession,
    user: User = Depends(_desk),
):
    """إلغاء صرف استرداد محفظة بالخطأ — مدير النظام فقط."""
    if not _is_admin(user):
        raise HTTPException(
            status_code=403,
            detail="إلغاء صرف المحفظة متاح لمدير النظام فقط.",
        )
    from modules.customers.wallet_payout_cancel import cancel_wallet_payout

    form = await request.form()
    nxt = _safe_wallet_payout_next(_form_str(form, "next"))
    sep = "&" if "?" in nxt else "?"
    try:
        cancel_wallet_payout(
            db,
            purchase_id=int(purchase_id),
            reason=_form_str(form, "reason"),
            user_id=user.id,
        )
        db.commit()
    except (CustomersError, InvalidOperation, ValueError) as exc:
        db.rollback()
        return RedirectResponse(
            f"{nxt}{sep}error={quote(str(exc)[:200])}",
            status_code=302,
        )
    return RedirectResponse(
        f"{nxt}{sep}saved=payout_cancelled",
        status_code=302,
    )

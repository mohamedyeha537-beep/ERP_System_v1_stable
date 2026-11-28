"""إدارة عملاء الفندق من الاستقبال — بدون إنشاء حجز."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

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
from modules.customers.models import CustomerBusinessDomain
from modules.customers.service import (
    CustomersError,
    DEFAULT_CUSTOMERS_PAGE_SIZE,
    MAX_CUSTOMERS_PAGE_SIZE,
    create_customer,
    list_customers_page,
)
from modules.customers.stats import customer_stats_map_for_list
from modules.hotel.shift_session import enforce_hotel_shift_session

router = APIRouter(tags=["hotel-customers"])

_view_desk = require_any_permission(
    HOTEL_BOOKING_VIEW,
    HOTEL_BOOKING_CREATE,
    HOTEL_BOOKING_MANAGE,
    CUSTOMERS_VIEW,
    CUSTOMERS_MANAGE,
)
_manage_desk = require_any_permission(
    HOTEL_BOOKING_CREATE,
    HOTEL_BOOKING_MANAGE,
    CUSTOMERS_MANAGE,
)


def _can_manage_customers(user: User) -> bool:
    return (
        user_has_permission(user, CUSTOMERS_MANAGE)
        or user_has_permission(user, HOTEL_BOOKING_CREATE)
        or user_has_permission(user, HOTEL_BOOKING_MANAGE)
    )


@router.get("/admin/hotel/customers", response_class=HTMLResponse)
def hotel_customers_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_view_desk),
):
    enforce_hotel_shift_session(request, db, user)
    search = (request.query_params.get("q") or "").strip()
    customer_type = (request.query_params.get("type") or "").strip() or None
    try:
        page = max(1, int(request.query_params.get("page") or "1"))
    except ValueError:
        page = 1
    try:
        page_size = max(
            1,
            min(
                int(request.query_params.get("page_size") or str(DEFAULT_CUSTOMERS_PAGE_SIZE)),
                MAX_CUSTOMERS_PAGE_SIZE,
            ),
        )
    except ValueError:
        page_size = DEFAULT_CUSTOMERS_PAGE_SIZE
    # صفحة استقبال الفندق: دائماً عملاء الفندق (+مشترك/محجوز)
    domain = CustomerBusinessDomain.HOTEL
    customers, total_count, page, page_size = list_customers_page(
        db,
        search=search or None,
        only_active=True,
        customer_type=customer_type,
        business_domain=domain,
        page=page,
        page_size=page_size,
    )
    page_count = max(1, (total_count + page_size - 1) // page_size) if total_count else 1
    stats_map = customer_stats_map_for_list(db, customers)
    customer_rows = [(c, stats_map[int(c.id)]) for c in customers]
    return templates.TemplateResponse(
        "hotel/customers_desk.html",
        {
            "request": request,
            "customer_rows": customer_rows,
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "page_count": page_count,
            "search": search,
            "customer_type": customer_type or "",
            "can_manage": _can_manage_customers(user),
            "saved": request.query_params.get("saved"),
            "error": request.query_params.get("error"),
            "active": "customers",
        },
    )


@router.post("/admin/hotel/customers/add", response_class=HTMLResponse)
def hotel_customers_add(
    request: Request,
    db: DBSession,
    user: User = Depends(_manage_desk),
    phone: str = Form(...),
    name: str = Form(""),
    email: str = Form(""),
    notes: str = Form(""),
    customer_type: str = Form("INDIVIDUAL"),
    company_name: str = Form(""),
):
    enforce_hotel_shift_session(request, db, user)
    try:
        create_customer(
            db,
            phone=phone,
            name=name,
            email=email,
            notes=notes,
            customer_type=customer_type,
            company_name=company_name or None,
            business_domain=CustomerBusinessDomain.HOTEL,
        )
        db.commit()
    except CustomersError as exc:
        db.rollback()
        return RedirectResponse(
            f"/admin/hotel/customers?error={quote(str(exc))}",
            status_code=302,
        )
    return RedirectResponse("/admin/hotel/customers?saved=1", status_code=302)

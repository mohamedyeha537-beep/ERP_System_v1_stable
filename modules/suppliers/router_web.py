"""شاشة الموردين المستقلة."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse

from app.deps import DBSession, require_any_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE
from modules.authz.service import user_has_permission
from modules.payments.models import PurchaseKind
from modules.suppliers.service import list_suppliers, suppliers_summary

router = APIRouter(prefix="/admin/suppliers", tags=["suppliers"])
_perm = require_any_permission(PURCHASE_INVOICES_MANAGE, PURCHASES_MANAGE)


@router.get("", response_class=HTMLResponse)
def suppliers_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_perm),
    q: str = Query(""),
    kind: str = Query("inventory"),
    balance_only: int = Query(0, ge=0, le=1),
    sort: str = Query("outstanding"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    from modules.platform.business_domain import domain_label, resolve_finance_domain

    domain = resolve_finance_domain(user, request.session)
    kind_map = {
        "inventory": PurchaseKind.INVENTORY,
        "expense": PurchaseKind.EXPENSE,
        "asset": PurchaseKind.ASSET,
        "all": None,
    }
    kind_key = (kind or "inventory").lower()
    pk = kind_map.get(kind_key, PurchaseKind.INVENTORY)
    only_bal = balance_only == 1
    sort_key = (sort or "outstanding").lower()
    if sort_key not in ("outstanding", "name", "last"):
        sort_key = "outstanding"

    all_rows = list_suppliers(
        db,
        q=q,
        kind=pk,
        domain=domain,
        balance_only=only_bal,
        sort=sort_key,
    )
    summary = suppliers_summary(all_rows)
    total_count = len(all_rows)
    offset = (page - 1) * page_size
    rows = all_rows[offset : offset + page_size]

    return templates.TemplateResponse(
        "admin_suppliers.html",
        {
            "request": request,
            "rows": rows,
            "summary": summary,
            "q": q or "",
            "kind_filter": kind_key if kind_key in kind_map else "inventory",
            "balance_only": only_bal,
            "sort": sort_key,
            "domain_label": domain_label(domain) if domain else "الكل",
            "page": page,
            "page_size": page_size,
            "total_count": total_count,
            "has_prev": page > 1,
            "has_next": offset + len(rows) < total_count,
            "quote": quote,
            "can_pay": user_has_permission(user, PURCHASES_MANAGE),
        },
    )

"""صفحة أدمن لرقم تحذير تكرار الشراء دون مبيعات مقابلة."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.deps import DBSession, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import ADMIN_SETTINGS
from modules.inventory.purchase_sales_alert import (
    alert_period,
    find_repeat_purchase_gaps,
    resolve_alert_phone,
    save_alert_phone,
    scan_and_notify,
)
from modules.settings.service import get_bool

router = APIRouter(tags=["purchase-sales-alerts"])
_admin = require_permission(ADMIN_SETTINGS)


def _page(
    request: Request,
    db,
    *,
    error: str = "",
    saved: bool = False,
    scan_note: str = "",
):
    start, end = alert_period(db)
    gaps = find_repeat_purchase_gaps(db, start=start, end=end)
    return templates.TemplateResponse(
        "admin_purchase_sales_alerts.html",
        {
            "request": request,
            "phone": resolve_alert_phone(db),
            "gaps": gaps,
            "period_start": start,
            "period_end": end,
            "messaging_enabled": get_bool(db, "messaging_enabled", False),
            "error": error,
            "saved": saved,
            "scan_note": scan_note,
        },
    )


@router.get("/admin/purchase-sales-alerts", response_class=HTMLResponse)
def purchase_sales_alerts_page(
    request: Request,
    db: DBSession,
    _: User = Depends(_admin),
    saved: str = "",
):
    return _page(request, db, saved=saved == "1")


@router.post("/admin/purchase-sales-alerts")
def purchase_sales_alerts_save(
    request: Request,
    db: DBSession,
    _: User = Depends(_admin),
    phone: str = Form(""),
):
    try:
        save_alert_phone(db, phone)
        db.commit()
    except ValueError as exc:
        db.rollback()
        return _page(request, db, error=str(exc))
    return RedirectResponse("/admin/purchase-sales-alerts?saved=1", status_code=303)


@router.post("/admin/purchase-sales-alerts/scan")
def purchase_sales_alerts_scan(
    request: Request,
    db: DBSession,
    _: User = Depends(_admin),
):
    sent = scan_and_notify(db)
    if sent:
        note = f"أُرسل تحذير عن {sent} صنف إلى رقم الهاتف المحفوظ."
    else:
        note = "لا تحذير جديد للإرسال الآن."
    return _page(request, db, scan_note=note)

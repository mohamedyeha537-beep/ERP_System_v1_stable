"""شاشة العجوزات والزيادات — قرار إداري فقط."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.deps import DBSession, require_any_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import PAYMENTS_MANAGE, PURCHASES_MANAGE, TREASURY_HANDOFF_APPROVE
from modules.payments.shift_variances import (
    ShiftVarianceError,
    cancel_variance_after_investigation,
    charge_variance_to_employee,
    count_pending_variances,
    employee_shortage_recurrence,
    list_shift_variances,
    restore_shortage_to_treasury,
    settle_variance_admin,
)

router = APIRouter(prefix="/admin/shift-variances", tags=["shift-variances"])
_perm = require_any_permission(PAYMENTS_MANAGE, PURCHASES_MANAGE, TREASURY_HANDOFF_APPROVE)


@router.get("", response_class=HTMLResponse)
def variances_page(
    request: Request,
    db: DBSession,
    user: User = Depends(_perm),
    status: str = "",
):
    from modules.platform.business_domain import domain_label, resolve_finance_domain

    st = (status or "").strip() or None
    domain = resolve_finance_domain(user, request.session)
    return templates.TemplateResponse(
        "admin_shift_variances.html",
        {
            "request": request,
            "rows": list_shift_variances(db, status=st, domain=domain),
            "status_filter": st or "",
            "pending_count": count_pending_variances(db, domain=domain),
            "recurrence": employee_shortage_recurrence(db, domain=domain),
            "finance_domain": domain.value if domain else None,
            "domain_label": domain_label(domain) if domain else "الكل",
            "saved": request.query_params.get("saved"),
            "err": request.query_params.get("err"),
        },
    )


@router.post("/{variance_id}/charge")
def variance_charge(
    variance_id: int,
    db: DBSession,
    user: User = Depends(_perm),
    note: str = Form(""),
    employee_id: str = Form(""),
):
    emp = int(employee_id) if (employee_id or "").strip().isdigit() else None
    try:
        charge_variance_to_employee(
            db,
            variance_id=variance_id,
            resolved_by_id=user.id,
            note=note,
            employee_id=emp,
        )
        db.commit()
    except ShiftVarianceError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/shift-variances?err=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/shift-variances?saved=charged", status_code=302)


@router.post("/{variance_id}/settle")
def variance_settle(
    variance_id: int,
    db: DBSession,
    user: User = Depends(_perm),
    note: str = Form(...),
):
    try:
        settle_variance_admin(
            db, variance_id=variance_id, resolved_by_id=user.id, note=note
        )
        db.commit()
    except ShiftVarianceError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/shift-variances?err=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/shift-variances?saved=settled", status_code=302)


@router.post("/{variance_id}/cancel")
def variance_cancel(
    variance_id: int,
    db: DBSession,
    user: User = Depends(_perm),
    note: str = Form(...),
):
    try:
        cancel_variance_after_investigation(
            db, variance_id=variance_id, resolved_by_id=user.id, note=note
        )
        db.commit()
    except ShiftVarianceError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/shift-variances?err=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/shift-variances?saved=cancelled", status_code=302)


@router.post("/{variance_id}/restore-to-treasury")
def variance_restore_to_treasury(
    variance_id: int,
    db: DBSession,
    user: User = Depends(_perm),
    destination: str = Form("reception"),
    note: str = Form(""),
):
    try:
        restore_shortage_to_treasury(
            db,
            variance_id=variance_id,
            destination=destination,
            resolved_by_id=user.id,
            note=note,
        )
        db.commit()
    except ShiftVarianceError as exc:
        db.rollback()
        return RedirectResponse(
            "/admin/shift-variances?err=" + quote(str(exc)), status_code=302
        )
    return RedirectResponse("/admin/shift-variances?saved=restored", status_code=302)

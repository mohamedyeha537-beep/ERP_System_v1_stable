"""لوحة أدمن: تتبع حركات جلسات المطعم / الفندق / المغسلة."""
from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.datetime_local import now_local, parse_local_date_range
from app.deps import DBSession, require_any_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import (
    HOTEL_BOOKING_MANAGE,
    HOTEL_FINANCE_CLOSE,
    REPORTS_VIEW,
)
from modules.hr.service import list_employees
from modules.platform.business_domain import reports_show_pos_sections
from modules.platform.module_registry import HOTEL_BOOKING, module_enabled_map
from modules.session_activity.models import (
    DOMAIN_HOTEL,
    DOMAIN_LAUNDRY,
    DOMAIN_RESTAURANT,
)
from modules.session_activity.service import (
    ACTION_LABELS_AR,
    DOMAIN_LABELS_AR,
    day_bounds_utc,
    list_events,
    list_laundry_session_keys,
    parse_laundry_session_key,
)

router = APIRouter(prefix="/admin/session-activity", tags=["session-activity"])

_view = require_any_permission(REPORTS_VIEW, HOTEL_BOOKING_MANAGE, HOTEL_FINANCE_CLOSE)

_PAGE = 40

FRAUD_PROPOSAL = [
    {
        "signal": "إضافة ثم حذف سريع متكرر لنفس الصنف",
        "meaning": "إخفاء مبيعات / تجربة تلاعب بالدرج",
    },
    {
        "signal": "تخفيض كمية بعد إرسال المطبخ ثم إعادة إضافة",
        "meaning": "تجاوز تتبع المطبخ",
    },
    {
        "signal": "سعر وحدة أقل من كتالوج بدون صلاحية تعديل فاتورة",
        "meaning": "تلاعب بالسعر",
    },
    {
        "signal": "شحن مغسلة ثم إلغاء/عكس غير موثّق",
        "meaning": "إسقاط مستحقات شقة",
    },
    {
        "signal": "تكرار عجز درج لنفس العامل",
        "meaning": "اختلاس نقدي محتمل (يربط بـ عجز الورديات)",
    },
    {
        "signal": "نشاط خارج ساعات الوردية / عامل مختلف عن صاحب الجلسة",
        "meaning": "مشاركة رقم سري / جلسة مفتوحة",
    },
]


def _default_date_range() -> tuple[str, str]:
    today = now_local().date()
    start = today - timedelta(days=14)
    return start.isoformat(), today.isoformat()


def _parse_dates(date_from: str | None, date_to: str | None):
    d_from_s, d_to_s = _default_date_range()
    if date_from:
        d_from_s = date_from[:10]
    if date_to:
        d_to_s = date_to[:10]
    bounds = parse_local_date_range(d_from_s, d_to_s)
    return date.fromisoformat(d_from_s), date.fromisoformat(d_to_s), bounds


def _domain_available(db, user: User, request: Request) -> dict[str, bool]:
    mods = module_enabled_map(db)
    show_pos = reports_show_pos_sections(user, request.session)
    show_hotel = bool(mods.get(HOTEL_BOOKING))
    return {
        DOMAIN_RESTAURANT: show_pos,
        DOMAIN_HOTEL: show_hotel,
        DOMAIN_LAUNDRY: show_hotel,
    }


@router.get("", response_class=HTMLResponse)
def session_activity_hub(
    request: Request,
    db: DBSession,
    user: User = Depends(_view),
):
    from modules.session_activity.fraud_signals import scan_restaurant_fraud_signals

    available = _domain_available(db, user, request)
    live_hits = []
    if available.get(DOMAIN_RESTAURANT):
        try:
            live_hits = scan_restaurant_fraud_signals(db)
        except Exception:  # noqa: BLE001
            live_hits = []
    return templates.TemplateResponse(
        "admin_session_activity_hub.html",
        {
            "request": request,
            "available": available,
            "domain_labels": DOMAIN_LABELS_AR,
            "fraud_proposal": FRAUD_PROPOSAL,
            "fraud_hits": live_hits,
        },
    )


@router.get("/{domain}", response_class=HTMLResponse)
def session_activity_sessions(
    request: Request,
    db: DBSession,
    domain: str,
    user: User = Depends(_view),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    employee_id: str | None = Query(None),
    status: str = Query("all"),
    page: int = Query(1, ge=1),
):
    domain_s = (domain or "").strip().lower()
    if domain_s not in (DOMAIN_RESTAURANT, DOMAIN_HOTEL, DOMAIN_LAUNDRY):
        return RedirectResponse("/admin/session-activity", status_code=302)

    available = _domain_available(db, user, request)
    if not available.get(domain_s):
        return RedirectResponse("/admin/session-activity", status_code=302)

    d_from, d_to, bounds = _parse_dates(date_from, date_to)
    emp_id: int | None = None
    if (employee_id or "").strip().isdigit():
        emp_id = int(employee_id.strip())

    offset = (page - 1) * _PAGE
    pos_rows = []
    hotel_rows = []
    laundry_rows = []
    total = 0

    if domain_s == DOMAIN_RESTAURANT:
        from modules.pos_shifts.shift_reports import list_shifts_index

        pos_rows, total = list_shifts_index(
            db,
            status_filter=status,
            date_from=bounds[0] if bounds else None,
            date_to=bounds[1] if bounds else None,
            employee_id=emp_id,
            limit=_PAGE,
            offset=offset,
        )
    elif domain_s == DOMAIN_HOTEL:
        from modules.hotel.shift_service import list_hotel_shifts_index

        hotel_rows, total = list_hotel_shifts_index(
            db,
            status_filter=status,
            date_from=bounds[0] if bounds else None,
            date_to=bounds[1] if bounds else None,
            employee_id=emp_id,
            limit=_PAGE,
            offset=offset,
        )
    else:
        laundry_rows, total = list_laundry_session_keys(
            db,
            date_from=bounds[0] if bounds else None,
            date_to=bounds[1] if bounds else None,
            employee_id=emp_id,
            limit=_PAGE,
            offset=offset,
        )

    pages = max(1, (total + _PAGE - 1) // _PAGE)
    q = {
        "date_from": d_from.isoformat(),
        "date_to": d_to.isoformat(),
        "status": status,
        "page": str(page),
    }
    if emp_id is not None:
        q["employee_id"] = str(emp_id)

    return templates.TemplateResponse(
        "admin_session_activity_sessions.html",
        {
            "request": request,
            "domain": domain_s,
            "domain_label": DOMAIN_LABELS_AR.get(domain_s, domain_s),
            "date_from": d_from.isoformat(),
            "date_to": d_to.isoformat(),
            "employee_id": emp_id,
            "status_filter": status,
            "employees": list_employees(db),
            "pos_rows": pos_rows,
            "hotel_rows": hotel_rows,
            "laundry_rows": laundry_rows,
            "total": total,
            "page": page,
            "pages": pages,
            "filter_qs": urlencode(q),
        },
    )


@router.get("/{domain}/{session_key}", response_class=HTMLResponse)
def session_activity_timeline(
    request: Request,
    db: DBSession,
    domain: str,
    session_key: str,
    user: User = Depends(_view),
    action: str | None = Query(None),
    q: str | None = Query(None),
    employee_id: str | None = Query(None),
    page: int = Query(1, ge=1),
):
    domain_s = (domain or "").strip().lower()
    if domain_s not in (DOMAIN_RESTAURANT, DOMAIN_HOTEL, DOMAIN_LAUNDRY):
        return RedirectResponse("/admin/session-activity", status_code=302)

    available = _domain_available(db, user, request)
    if not available.get(domain_s):
        return RedirectResponse("/admin/session-activity", status_code=302)

    shift_id: int | None = None
    actor_emp: int | None = None
    day_from = None
    day_to = None
    session_title = session_key
    session_meta: dict = {}

    if domain_s == DOMAIN_LAUNDRY:
        emp_id, day = parse_laundry_session_key(session_key)
        actor_emp = emp_id
        if day is not None:
            day_from, day_to = day_bounds_utc(day)
        session_title = f"مغسلة — {(emp_id and f'موظف #{emp_id}') or 'بدون موظف'} — {day or ''}"
        session_meta = {"employee_id": emp_id, "day": str(day) if day else None}
    else:
        if not (session_key or "").strip().isdigit():
            return RedirectResponse(f"/admin/session-activity/{domain_s}", status_code=302)
        shift_id = int(session_key)
        if domain_s == DOMAIN_RESTAURANT:
            from modules.pos_shifts.models import PosShift

            shift = db.get(PosShift, shift_id)
            if shift is None:
                return RedirectResponse(f"/admin/session-activity/{domain_s}", status_code=302)
            label = ""
            if shift.employee_id:
                from modules.hr.models import Employee

                e = db.get(Employee, shift.employee_id)
                if e:
                    label = (e.full_name_ar or "").strip()
            session_title = f"جلسة كاشير #{shift_id}" + (f" — {label}" if label else "")
            session_meta = {
                "status": getattr(shift.status, "value", str(shift.status)),
                "opened_at": shift.opened_at,
                "closed_at": shift.closed_at,
            }
        else:
            from modules.hotel.shift_models import HotelShift

            shift = db.get(HotelShift, shift_id)
            if shift is None:
                return RedirectResponse(f"/admin/session-activity/{domain_s}", status_code=302)
            label = (shift.shift_name_ar or "").strip()
            session_title = f"وردية فندق #{shift_id}" + (f" — {label}" if label else "")
            session_meta = {
                "status": getattr(shift.status, "value", str(shift.status)),
                "opened_at": shift.opened_at,
                "closed_at": shift.closed_at,
            }

    filt_emp: int | None = None
    if (employee_id or "").strip().isdigit():
        filt_emp = int(employee_id.strip())
        if actor_emp is None:
            actor_emp = filt_emp

    offset = (page - 1) * 100
    events, total = list_events(
        db,
        domain=domain_s,
        shift_id=shift_id,
        actor_employee_id=actor_emp if domain_s == DOMAIN_LAUNDRY else filt_emp,
        day_from=day_from,
        day_to=day_to,
        action=(action or "").strip() or None,
        q=(q or "").strip() or None,
        limit=100,
        offset=offset,
    )
    pages = max(1, (total + 99) // 100)

    import json as _json

    event_rows = []
    for ev in events:
        meta = {}
        before = None
        after = None
        try:
            if ev.meta_json:
                meta = _json.loads(ev.meta_json) or {}
        except Exception:  # noqa: BLE001
            meta = {}
        try:
            if ev.before_json:
                before = _json.loads(ev.before_json)
        except Exception:  # noqa: BLE001
            before = ev.before_json
        try:
            if ev.after_json:
                after = _json.loads(ev.after_json)
        except Exception:  # noqa: BLE001
            after = ev.after_json
        sale_id = meta.get("sale_id")
        if sale_id is None and ev.entity_type == "sale" and ev.entity_id:
            sale_id = ev.entity_id
        booking_id = meta.get("booking_id")
        if booking_id is None and ev.entity_type == "booking" and ev.entity_id:
            booking_id = ev.entity_id
        event_rows.append(
            {
                "ev": ev,
                "before": before,
                "after": after,
                "sale_id": sale_id,
                "booking_id": booking_id,
            }
        )

    return templates.TemplateResponse(
        "admin_session_activity_timeline.html",
        {
            "request": request,
            "domain": domain_s,
            "domain_label": DOMAIN_LABELS_AR.get(domain_s, domain_s),
            "session_key": session_key,
            "session_title": session_title,
            "session_meta": session_meta,
            "event_rows": event_rows,
            "total": total,
            "page": page,
            "pages": pages,
            "action_filter": (action or "").strip(),
            "q": (q or "").strip(),
            "employee_id": filt_emp,
            "action_labels": ACTION_LABELS_AR,
            "fraud_proposal": FRAUD_PROPOSAL,
        },
    )

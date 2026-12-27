from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from app.deps import DBSession, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import (
    CATALOG_WRITE,
    INVENTORY_ADJUST,
    INVENTORY_VIEW,
    WAREHOUSES_MANAGE,
)
from modules.catalog.models import Product, ProductKind
from modules.catalog.service import list_stockable_products
from modules.inventory.inventory_page import (
    FILTER_ALL,
    PAGE_SIZE_OPTIONS,
    SORT_MOST_REQUESTED,
    SORT_MOST_USED,
    SORT_NAME,
    build_inventory_page,
)
from modules.inventory.loss_reasons import get_loss_reasons
from modules.inventory.models import StockMovementType
from modules.inventory.product_ledger import (
    LedgerError,
    apply_stock_count,
    apply_waste,
    bom_usage_for_component,
    build_product_ledger,
)
from modules.inventory.service import (
    apply_movement,
    get_balance,
    get_main_warehouse,
    get_warehouse,
    default_inventory_warehouse_id,
    list_sales_deduction_warehouses,
    list_warehouses,
    low_stock_by_warehouse,
    low_stock_products,
    reconcile_all_stock_balances,
    resolve_warehouse_id,
)
from modules.inventory.transfer_service import create_transfer_request_between

router = APIRouter(prefix="/inventory", tags=["inventory"])


def _has_direct_stock(product: Product) -> bool:
    """رصيد مخزني مباشر = مكوّنات المخزون فقط (لا منتجات نهائية للبيع)."""
    return product.kind == ProductKind.STOCK_ONLY


def _parse_warehouse_id(db, raw: str | None) -> int:
    if raw:
        try:
            return resolve_warehouse_id(db, int(raw))
        except Exception:
            pass
    return default_inventory_warehouse_id(db)


@router.get("/low-stock/export.csv")
def low_stock_export_csv(
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
) -> Response:
    from modules.inventory.export import low_stock_export_csv as build_csv

    warehouse_id = _parse_warehouse_id(db, w)
    warehouses = list_warehouses(db)
    current_wh = next(
        (x for x in warehouses if x.id == warehouse_id), get_main_warehouse(db)
    )
    return build_csv(db, warehouse_id, current_wh.name_ar)


@router.get("/low-stock/export.xlsx")
def low_stock_export_xlsx(
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
) -> Response:
    from modules.inventory.export import low_stock_export_xlsx as build_xlsx

    warehouse_id = _parse_warehouse_id(db, w)
    warehouses = list_warehouses(db)
    current_wh = next(
        (x for x in warehouses if x.id == warehouse_id), get_main_warehouse(db)
    )
    return build_xlsx(db, warehouse_id, current_wh.name_ar)


@router.get("/export.csv")
def inventory_export_csv(
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
    q: str | None = Query(None),
    sort: str = Query(SORT_NAME),
    stock: str = Query(FILTER_ALL),
    scope: str = Query("all"),
    ids: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
) -> Response:
    from modules.inventory.export import inventory_export_csv as build_csv

    warehouse_id = _parse_warehouse_id(db, w)
    warehouses = list_warehouses(db)
    sales_deduction_warehouses = list_sales_deduction_warehouses(db)
    current_wh = next((x for x in warehouses if x.id == warehouse_id), get_main_warehouse(db))
    scope_norm = (scope or "all").strip().lower()
    if scope_norm not in ("all", "selected"):
        raise HTTPException(status_code=400, detail="نطاق التصدير غير صالح.")
    return build_csv(
        db,
        warehouse_id,
        current_wh.name_ar,
        search_q=q or "",
        sort=sort,
        stock_filter=stock,
        scope=scope_norm,
        ids_raw=ids,
        start_str=start,
        end_str=end,
    )


@router.get("/export.xlsx")
def inventory_export_xlsx(
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
    q: str | None = Query(None),
    sort: str = Query(SORT_NAME),
    stock: str = Query(FILTER_ALL),
    scope: str = Query("all"),
    ids: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
) -> Response:
    from modules.inventory.export import inventory_export_xlsx as build_xlsx

    warehouse_id = _parse_warehouse_id(db, w)
    warehouses = list_warehouses(db)
    current_wh = next((x for x in warehouses if x.id == warehouse_id), get_main_warehouse(db))
    scope_norm = (scope or "all").strip().lower()
    if scope_norm not in ("all", "selected"):
        raise HTTPException(status_code=400, detail="نطاق التصدير غير صالح.")
    return build_xlsx(
        db,
        warehouse_id,
        current_wh.name_ar,
        search_q=q or "",
        sort=sort,
        stock_filter=stock,
        scope=scope_norm,
        ids_raw=ids,
        start_str=start,
        end_str=end,
    )


@router.get("/integrity", response_class=HTMLResponse)
def inventory_integrity_day(
    request: Request,
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    day: str | None = Query(None),
):
    from datetime import date as date_cls

    from modules.inventory.integrity_report import daily_integrity_summary

    target = None
    if day:
        try:
            target = date_cls.fromisoformat(day.strip())
        except ValueError:
            target = None
    summary = daily_integrity_summary(db, day=target)
    return templates.TemplateResponse(
        "inventory_integrity.html",
        {
            "request": request,
            "summary": summary,
        },
    )


@router.get("", response_class=HTMLResponse)
def inventory_home(
    request: Request,
    db: DBSession,
    _: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
    q: str | None = Query(None),
    sort: str = Query(SORT_NAME),
    stock: str = Query(FILTER_ALL),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
):
    warehouses = list_warehouses(db)
    sales_deduction_warehouses = list_sales_deduction_warehouses(db)
    warehouse_id = _parse_warehouse_id(db, w)
    current_wh = next((x for x in warehouses if x.id == warehouse_id), get_main_warehouse(db))
    # لا تُعدّل الأرصدة في كل فتح للصفحة — reconcile عند الطلب فقط (?reconcile=1)
    if (request.query_params.get("reconcile") or "").strip() in ("1", "true", "yes"):
        reconcile_all_stock_balances(db)
    all_products = list_stockable_products(db)
    from modules.inventory.service import _movement_sums_for_warehouse

    sums = _movement_sums_for_warehouse(db, warehouse_id)
    balances = {p.id: sums.get(p.id, Decimal("0")) for p in all_products}
    low = low_stock_products(db, warehouse_id)
    stockable_ids = {p.id for p in all_products}
    low = [(p, qty) for (p, qty) in low if p.id in stockable_ids]
    low.sort(key=lambda row: Decimal(str(row[1] or 0)))
    low_all = low_stock_by_warehouse(db)
    from modules.inventory.buildable import (
        affected_finals_by_component,
        final_shortage_reports,
    )

    # نواقص المنتجات النهائية عند وجود نفاد فقط (تجنّب مسح كل الوصفات دائماً)
    final_shortages = []
    affected_finals: dict = {}
    if low:
        final_shortages = final_shortage_reports(db, warehouse_id=warehouse_id)
        affected_finals = affected_finals_by_component(final_shortages)
    from modules.reporting import queries as report_queries

    avg_costs = report_queries.avg_unit_cost_per_product(db)
    inv_page = build_inventory_page(
        db,
        warehouse_id,
        search_q=q or "",
        sort=sort,
        stock_filter=stock,
        page=page,
        page_size=page_size,
        avg_costs=avg_costs,
        get_balance_fn=None,
    )
    from app.datetime_local import format_local_dt, local_period_bounds, now_local

    month_start, _ = local_period_bounds("month")
    export_start_default = format_local_dt(month_start, "%Y-%m-%d")
    export_end_default = format_local_dt(now_local(), "%Y-%m-%d")
    return templates.TemplateResponse(
        "inventory.html",
        {
            "request": request,
            "all_products": all_products,
            "inventory_rows": inv_page.rows,
            "balances": balances,
            "avg_costs": avg_costs,
            "inventory_total": inv_page.inventory_total,
            "low_stock": low,
            "low_stock_all": low_all,
            "final_shortages": final_shortages,
            "affected_finals": affected_finals,
            "warehouses": warehouses,
            "sales_deduction_warehouses": sales_deduction_warehouses,
            "current_warehouse": current_wh,
            "warehouse_id": warehouse_id,
            "search_q": inv_page.search_q,
            "sort": inv_page.sort,
            "stock_filter": inv_page.stock_filter,
            "filter_all": FILTER_ALL,
            "filter_low": "low",
            "filter_in_stock": "in_stock",
            "filter_zero": "zero",
            "filter_negative": "negative",
            "page": inv_page.page,
            "page_size": inv_page.page_size,
            "total_pages": inv_page.total_pages,
            "total_count": inv_page.total_count,
            "page_size_options": PAGE_SIZE_OPTIONS,
            "sort_name": SORT_NAME,
            "sort_most_requested": SORT_MOST_REQUESTED,
            "sort_most_used": SORT_MOST_USED,
            "export_start_default": export_start_default,
            "export_end_default": export_end_default,
        },
    )


@router.post("/products/sales-warehouse", response_class=HTMLResponse)
def inventory_products_sales_warehouse_bulk(
    db: DBSession,
    _: User = Depends(require_permission(CATALOG_WRITE)),
    product_ids: list[int] = Form(default=[]),
    sales_warehouse_id: str = Form(""),
    w: str = Form(""),
    q: str = Form(""),
    sort: str = Form(SORT_NAME),
    page: int = Form(1),
    page_size: int = Form(25),
):
    back = f"/inventory?w={w or ''}&page={page}&page_size={page_size}&sort={sort}"
    if q.strip():
        from urllib.parse import quote

        back += "&q=" + quote(q.strip())
    if not product_ids:
        return RedirectResponse(back + "&err=no_products", status_code=302)

    target_id: int | None = None
    if sales_warehouse_id.strip():
        try:
            target_id = int(sales_warehouse_id.strip())
        except ValueError:
            return RedirectResponse(back + "&err=sales_warehouse", status_code=302)
        wh = get_warehouse(db, target_id)
        if wh is None or not wh.is_active or not wh.deduct_sales_enabled:
            return RedirectResponse(back + "&err=sales_warehouse", status_code=302)

    products = list(
        db.scalars(
            select(Product).where(
                Product.id.in_(product_ids),
                Product.kind == ProductKind.STOCK_ONLY,
            )
        ).all()
    )
    for p in products:
        p.sales_warehouse_id = target_id
    db.commit()
    return RedirectResponse(back + f"&assigned={len(products)}", status_code=302)


@router.post("/products/transfer", response_class=HTMLResponse)
def inventory_products_transfer_bulk(
    db: DBSession,
    user: User = Depends(require_permission(WAREHOUSES_MANAGE)),
    product_ids: list[int] = Form(default=[]),
    quantities: list[str] = Form(default=[]),
    from_warehouse_id: int = Form(...),
    to_warehouse_id: str = Form(""),
    note: str = Form(""),
    w: str = Form(""),
    q: str = Form(""),
    sort: str = Form(SORT_NAME),
    page: int = Form(1),
    page_size: int = Form(25),
):
    back = f"/inventory?w={w or from_warehouse_id}&page={page}&page_size={page_size}&sort={sort}"
    if q.strip():
        from urllib.parse import quote

        back += "&q=" + quote(q.strip())
    if not product_ids:
        return RedirectResponse(back + "&err=no_products", status_code=302)
    try:
        target_id = int(to_warehouse_id.strip())
    except ValueError:
        return RedirectResponse(back + "&err=transfer_target", status_code=302)
    if target_id == from_warehouse_id:
        return RedirectResponse(back + "&err=transfer_target", status_code=302)

    lines: list[tuple[int, Decimal]] = []
    for pid, raw_qty in zip(product_ids, quantities):
        try:
            qty = Decimal((raw_qty or "0").strip() or "0")
        except Exception:
            return RedirectResponse(back + "&err=transfer_qty", status_code=302)
        if qty > 0:
            lines.append((int(pid), qty))
    if not lines:
        return RedirectResponse(back + "&err=transfer_qty", status_code=302)

    try:
        transfer = create_transfer_request_between(
            db,
            from_warehouse_id=from_warehouse_id,
            to_warehouse_id=target_id,
            lines=lines,
            user_id=user.id,
            note=note or None,
        )
        db.commit()
    except Exception as e:
        db.rollback()
        from urllib.parse import quote

        return RedirectResponse(back + "&err=" + quote(str(e)), status_code=302)
    return RedirectResponse(back + f"&transfer_created={transfer.id}", status_code=302)


@router.post("/movement", response_class=HTMLResponse)
def inventory_movement(
    request: Request,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_ADJUST)),
    product_id: int = Form(...),
    quantity: str = Form(...),
    movement_type: str = Form(...),
    note: str = Form(""),
    warehouse_id: int = Form(...),
):
    qty = Decimal(quantity.strip())
    try:
        mt = StockMovementType(movement_type)
    except ValueError:
        return RedirectResponse("/inventory?err=type", status_code=302)
    if mt == StockMovementType.SALE:
        return RedirectResponse("/inventory?err=sale_via_pos", status_code=302)
    if mt == StockMovementType.CONSUMPTION:
        return RedirectResponse("/inventory?err=type", status_code=302)
    # شراء/مزامنة فقط عبر فاتورة المشتريات الرسمية — يمنع تضخيم المخزون بلا مستند
    if mt in (StockMovementType.PURCHASE, StockMovementType.ONLINE_SYNC):
        return RedirectResponse(
            f"/inventory?w={warehouse_id}&err=purchase_via_invoice",
            status_code=302,
        )
    target = db.get(Product, product_id)
    if target is None or not _has_direct_stock(target):
        return RedirectResponse("/inventory?err=composite", status_code=302)
    delta = qty
    if mt == StockMovementType.ADJUSTMENT:
        pass
    else:
        delta = qty
    try:
        wid = resolve_warehouse_id(db, warehouse_id)
        apply_movement(
            db,
            product_id=product_id,
            quantity_delta=delta,
            movement_type=mt,
            user_id=user.id,
            warehouse_id=wid,
            sale_id=None,
            note=note.strip() or None,
        )
        db.commit()
    except Exception:
        db.rollback()
        return RedirectResponse(f"/inventory?w={warehouse_id}&err=stock", status_code=302)
    return RedirectResponse(f"/inventory?w={warehouse_id}", status_code=302)


def _ledger_redirect(product_id: int, warehouse_id: int, **qs: str) -> RedirectResponse:
    parts = [f"w={warehouse_id}"]
    for k, v in qs.items():
        if v:
            parts.append(f"{k}={v}")
    return RedirectResponse(
        f"/inventory/products/{product_id}?{'&'.join(parts)}",
        status_code=302,
    )


def _sales_history_for_product(db: DBSession, product_id: int, limit: int = 80):
    from modules.sales.models import Sale, SaleLine, SaleStatus

    return list(
        db.execute(
            select(SaleLine, Sale)
            .join(Sale, SaleLine.sale_id == Sale.id)
            .where(
                SaleLine.product_id == product_id,
                Sale.status == SaleStatus.COMPLETED,
            )
            .order_by(Sale.id.desc(), SaleLine.id.desc())
            .limit(limit)
        ).all()
    )


@router.get("/products/{product_id}", response_class=HTMLResponse)
def product_ledger_page(
    request: Request,
    product_id: int,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_VIEW)),
    w: str | None = Query(None),
):
    from modules.authz.service import user_has_permission

    product = db.get(Product, product_id)
    if product is None:
        return RedirectResponse("/catalog/products", status_code=302)
    warehouse_id = _parse_warehouse_id(db, w)
    can_adjust = user_has_permission(user, INVENTORY_ADJUST)
    ctx = {
        "request": request,
        "product": product,
        "warehouses": list_warehouses(db),
        "warehouse_id": warehouse_id,
        "can_adjust": can_adjust,
        "saved": request.query_params.get("saved") == "1",
        "error": (
            {
                "count": "تعذّر حفظ الجرد — تحقّق من الكمية.",
                "waste": "تعذّر تسجيل الهدر — تحقّق من الكمية والرصيد.",
                "reason": "سبب الهدر غير صالح — اختر من القائمة.",
            }.get(request.query_params.get("err") or "")
            or (request.query_params.get("err") or "")
        ),
        "loss_reasons": get_loss_reasons(db),
        "bom_usage": [],
        "ledger_rows": [],
        "inventory_lots": [],
        "current_balance": Decimal("0"),
        "sales_history": [],
        "buildable_report": None,
    }
    if _has_direct_stock(product):
        from modules.reporting import queries as report_queries

        bal = get_balance(db, product_id, warehouse_id)
        avg_costs = report_queries.avg_unit_cost_per_product(db)
        unit_cost = avg_costs.get(product_id)
        inventory_value = (
            (bal * unit_cost).quantize(Decimal("0.001"))
            if unit_cost is not None
            else Decimal("0")
        )
        ctx["current_balance"] = bal
        ctx["unit_cost"] = unit_cost
        ctx["inventory_value"] = inventory_value
        usage = bom_usage_for_component(db, product_id)
        bal = ctx["current_balance"]
        usage_with_buildable = []
        for parent, qty_per in usage:
            qp = Decimal(str(qty_per or 0))
            if qp > 0:
                can = Decimal(int(bal / qp)) if bal > 0 else Decimal("0")
            else:
                can = Decimal("0")
            usage_with_buildable.append((parent, qty_per, can))
        ctx["bom_usage"] = usage_with_buildable
        ctx["ledger_rows"] = build_product_ledger(
            db, product_id, warehouse_id=warehouse_id
        )
        from modules.inventory.lots import list_active_lots

        ctx["inventory_lots"] = list_active_lots(
            db, product_id=product_id, warehouse_id=warehouse_id
        )
    if product.kind == ProductKind.FINAL_SELLABLE:
        ctx["sales_history"] = _sales_history_for_product(db, product_id)
        from modules.inventory.buildable import analyze_final_buildable

        ctx["buildable_report"] = analyze_final_buildable(
            db, product_id, warehouse_id=warehouse_id
        )
    return templates.TemplateResponse("inventory_product_ledger.html", ctx)


@router.post("/products/{product_id}/count", response_class=HTMLResponse)
def product_stock_count(
    product_id: int,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_ADJUST)),
    warehouse_id: int = Form(...),
    counted_qty: str = Form(...),
    supervisor_pin: str = Form(""),
):
    from modules.inventory.integrity import (
        InventoryIntegrityError,
        count_gain_requires_supervisor,
        require_inventory_supervisor_pin,
    )
    from modules.inventory.service import get_balance, resolve_warehouse_id

    product = db.get(Product, product_id)
    if product is None or not _has_direct_stock(product):
        return RedirectResponse("/inventory", status_code=302)
    try:
        counted = Decimal((counted_qty or "").strip())
        wid = resolve_warehouse_id(db, warehouse_id)
        current = get_balance(db, product_id, wid)
        gain = counted - current
        actor_id = user.id
        if gain > 0 and count_gain_requires_supervisor(db, gain):
            pin_user = require_inventory_supervisor_pin(db, supervisor_pin)
            actor_id = pin_user or user.id
        apply_stock_count(
            db,
            product_id=product_id,
            warehouse_id=warehouse_id,
            counted_qty=counted,
            user_id=actor_id,
        )
        db.commit()
    except InventoryIntegrityError as e:
        db.rollback()
        from urllib.parse import quote

        return _ledger_redirect(product_id, warehouse_id, err=quote(str(e)))
    except (LedgerError, Exception):
        db.rollback()
        return _ledger_redirect(product_id, warehouse_id, err="count")
    return _ledger_redirect(product_id, warehouse_id, saved="1")


@router.post("/products/{product_id}/waste", response_class=HTMLResponse)
def product_waste(
    product_id: int,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_ADJUST)),
    warehouse_id: int = Form(...),
    quantity: str = Form(...),
    reason: str = Form(...),
    note: str = Form(""),
    supervisor_pin: str = Form(""),
):
    from modules.inventory.integrity import (
        InventoryIntegrityError,
        require_inventory_supervisor_pin,
        waste_requires_supervisor,
    )

    product = db.get(Product, product_id)
    if product is None or not _has_direct_stock(product):
        return RedirectResponse("/inventory", status_code=302)
    allowed = set(get_loss_reasons(db))
    reason_label = (reason or "").strip()
    if reason_label not in allowed:
        return _ledger_redirect(product_id, warehouse_id, err="reason")
    try:
        qty = Decimal((quantity or "").strip())
        actor_id = user.id
        if waste_requires_supervisor(db, qty):
            pin_user = require_inventory_supervisor_pin(db, supervisor_pin)
            actor_id = pin_user or user.id
        apply_waste(
            db,
            product_id=product_id,
            warehouse_id=warehouse_id,
            quantity=qty,
            reason_label=reason_label,
            user_id=actor_id,
            extra_note=note,
        )
        db.commit()
    except InventoryIntegrityError as e:
        db.rollback()
        from urllib.parse import quote

        return _ledger_redirect(product_id, warehouse_id, err=quote(str(e)))
    except (LedgerError, Exception):
        db.rollback()
        return _ledger_redirect(product_id, warehouse_id, err="waste")
    return _ledger_redirect(product_id, warehouse_id, saved="1")


def _parse_iso_date(raw: str | None, fallback: date) -> date:
    from datetime import date as date_cls

    s = (raw or "").strip()
    if not s:
        return fallback
    try:
        return date_cls.fromisoformat(s[:10])
    except ValueError:
        return fallback


@router.get("/waste", response_class=HTMLResponse)
def inventory_waste_hub(
    request: Request,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_ADJUST)),
    w: str | None = Query(None),
    tab: str = Query("record"),
    date_from: str = Query(""),
    date_to: str = Query(""),
    reason: str = Query(""),
):
    from datetime import date as date_cls

    from modules.authz.service import user_has_permission
    from modules.inventory.integrity import (
        DEFAULT_WASTE_QTY,
        WASTE_SUPERVISOR_QTY_KEY,
        _qty_setting,
    )
    from modules.inventory.waste_report import waste_movements_report

    warehouse_id = _parse_warehouse_id(db, w)
    today = date_cls.today()
    d_from = _parse_iso_date(date_from, today)
    d_to = _parse_iso_date(date_to, today)
    active_tab = (tab or "record").strip().lower()
    if active_tab not in ("record", "report"):
        active_tab = "record"
    products = [
        p
        for p in list_stockable_products(db)
        if _has_direct_stock(p)
    ]
    report = None
    if active_tab == "report":
        report = waste_movements_report(
            db,
            date_from=d_from,
            date_to=d_to,
            warehouse_id=warehouse_id,
            reason_label=(reason or "").strip() or None,
        )
    return templates.TemplateResponse(
        "inventory_waste_hub.html",
        {
            "request": request,
            "warehouses": list_warehouses(db),
            "warehouse_id": warehouse_id,
            "products": products,
            "loss_reasons": get_loss_reasons(db),
            "active_tab": active_tab,
            "date_from": d_from.isoformat(),
            "date_to": d_to.isoformat(),
            "reason_filter": (reason or "").strip(),
            "report": report,
            "waste_supervisor_qty": _qty_setting(
                db, WASTE_SUPERVISOR_QTY_KEY, DEFAULT_WASTE_QTY
            ),
            "can_view": user_has_permission(user, INVENTORY_VIEW),
            "saved": request.query_params.get("saved") == "1",
            "saved_n": request.query_params.get("n") or "",
            "error": request.query_params.get("err") or "",
        },
    )


@router.post("/waste", response_class=HTMLResponse)
def inventory_waste_hub_save(
    request: Request,
    db: DBSession,
    user: User = Depends(require_permission(INVENTORY_ADJUST)),
    warehouse_id: int = Form(...),
    supervisor_pin: str = Form(""),
    product_id: list[str] = Form([]),
    quantity: list[str] = Form([]),
    reason: list[str] = Form([]),
    note: list[str] = Form([]),
):
    from urllib.parse import quote

    from modules.inventory.integrity import (
        InventoryIntegrityError,
        require_inventory_supervisor_pin,
        waste_requires_supervisor,
    )
    from modules.inventory.product_ledger import LedgerError
    from modules.inventory.waste_report import apply_waste_lines

    allowed = set(get_loss_reasons(db))
    lines: list[dict] = []
    max_qty = Decimal("0")
    # FastAPI may pass single values as str when one row — normalize to lists
    pids = product_id if isinstance(product_id, list) else [product_id]
    qtys = quantity if isinstance(quantity, list) else [quantity]
    reasons = reason if isinstance(reason, list) else [reason]
    notes = note if isinstance(note, list) else [note]
    n = max(len(pids), len(qtys), len(reasons), len(notes))
    for i in range(n):
        pid_raw = (pids[i] if i < len(pids) else "").strip()
        qty_raw = (qtys[i] if i < len(qtys) else "").strip()
        reason_raw = (reasons[i] if i < len(reasons) else "").strip()
        note_raw = (notes[i] if i < len(notes) else "").strip()
        if not pid_raw and not qty_raw:
            continue
        if not pid_raw.isdigit():
            return RedirectResponse(
                f"/inventory/waste?w={warehouse_id}&err=" + quote("صنف غير صالح."),
                status_code=302,
            )
        try:
            qty = Decimal(qty_raw)
        except Exception:
            return RedirectResponse(
                f"/inventory/waste?w={warehouse_id}&err=" + quote("كمية غير صالحة."),
                status_code=302,
            )
        if reason_raw not in allowed:
            return RedirectResponse(
                f"/inventory/waste?w={warehouse_id}&err=" + quote("سبب الهدر غير صالح."),
                status_code=302,
            )
        prod = db.get(Product, int(pid_raw))
        if prod is None or not _has_direct_stock(prod):
            return RedirectResponse(
                f"/inventory/waste?w={warehouse_id}&err=" + quote("الصنف غير قابل للهالك المباشر."),
                status_code=302,
            )
        max_qty = max(max_qty, qty)
        lines.append(
            {
                "product_id": int(pid_raw),
                "quantity": qty,
                "reason": reason_raw,
                "note": note_raw,
            }
        )
    if not lines:
        return RedirectResponse(
            f"/inventory/waste?w={warehouse_id}&err=" + quote("أضف سطراً واحداً على الأقل."),
            status_code=302,
        )
    try:
        actor_id = user.id
        if waste_requires_supervisor(db, max_qty):
            pin_user = require_inventory_supervisor_pin(db, supervisor_pin)
            actor_id = pin_user or user.id
        apply_waste_lines(
            db,
            lines=lines,
            user_id=actor_id,
            warehouse_id=warehouse_id,
        )
        db.commit()
    except InventoryIntegrityError as e:
        db.rollback()
        return RedirectResponse(
            f"/inventory/waste?w={warehouse_id}&err=" + quote(str(e)),
            status_code=302,
        )
    except LedgerError as e:
        db.rollback()
        return RedirectResponse(
            f"/inventory/waste?w={warehouse_id}&err=" + quote(str(e)),
            status_code=302,
        )
    except Exception:
        db.rollback()
        return RedirectResponse(
            f"/inventory/waste?w={warehouse_id}&err=" + quote("تعذّر تسجيل الهالك."),
            status_code=302,
        )
    return RedirectResponse(
        f"/inventory/waste?w={warehouse_id}&saved=1&n={len(lines)}",
        status_code=302,
    )

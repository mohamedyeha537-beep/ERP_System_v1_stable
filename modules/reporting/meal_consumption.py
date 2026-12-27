"""تقرير مبيعات الوجبات واستهلاك المخزون ومقارنة الهدر."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.datetime_local import local_period_bounds, now_local
from modules.catalog.bom_explosion import BomExplosionError, merge_line_requirements
from modules.catalog.models import Product, ProductCategory
from modules.inventory.models import StockBalance, StockMovement, StockMovementType
from modules.refunds.models import SaleReturn, SaleReturnLine, SaleReturnStatus
from modules.reporting.exports import SheetSpec
from modules.reporting.queries import _range_utc, _sale_in_period, parse_custom_range
from modules.sales.models import Sale
from modules.sales.packaging import sale_requires_packaging

QTY = Decimal("0.0001")
TOL = Decimal("0.0001")

MEAL_PERIOD_LABELS = {
    "day": "اليوم",
    "week": "الأسبوع الحالي",
    "last_week": "الأسبوع الماضي",
    "month": "الشهر الحالي",
    "last_month": "الشهر الماضي",
    "year": "السنة الحالية",
    "custom": "فترة مخصصة",
}


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(QTY)


def meal_period_bounds(period: str) -> tuple[datetime, datetime]:
    now = now_local()
    if period == "last_week":
        this_week = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = this_week - timedelta(days=7)
        return start.astimezone(timezone.utc), this_week.astimezone(timezone.utc)
    if period == "last_month":
        this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if this_month.month == 1:
            prev = this_month.replace(year=this_month.year - 1, month=12)
        else:
            prev = this_month.replace(month=this_month.month - 1)
        return prev.astimezone(timezone.utc), this_month.astimezone(timezone.utc)
    return local_period_bounds(period)


def resolve_meal_period(
    period: str, start: str | None, end: str | None
) -> tuple[str, datetime, datetime]:
    if period == "custom":
        custom = parse_custom_range(start, end)
        if custom is None:
            s, e = meal_period_bounds("day")
            return "day", s, e
        return "custom", custom[0], custom[1]
    if period not in MEAL_PERIOD_LABELS:
        period = "month"
    s, e = meal_period_bounds(period)
    return period, s, e


def category_subtree_ids(db: Session, category_id: int) -> set[int]:
    out: set[int] = set()
    stack = [int(category_id)]
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out.add(pid)
        children = db.scalars(
            select(ProductCategory.id).where(ProductCategory.parent_id == pid)
        ).all()
        stack.extend(int(cid) for cid in children)
    return out


def list_meal_categories(db: Session) -> list[tuple[int, str]]:
    rows = list(
        db.scalars(
            select(ProductCategory).order_by(
                ProductCategory.sort_order, ProductCategory.name_ar, ProductCategory.id
            )
        ).all()
    )
    by_id = {int(c.id): c for c in rows}
    labels: list[tuple[int, str]] = []
    for cat in rows:
        name = cat.name_ar
        parent = by_id.get(int(cat.parent_id)) if cat.parent_id else None
        if parent is not None:
            name = f"{parent.name_ar} / {cat.name_ar}"
        labels.append((int(cat.id), name))
    labels.sort(key=lambda item: item[1])
    return labels


@dataclass
class MealSaleRow:
    product_id: int
    name: str
    category_name: str
    times_sold: int
    qty_sold: Decimal
    qty_returned: Decimal
    qty_net: Decimal
    revenue_net: Decimal


@dataclass
class IngredientRow:
    product_id: int
    name: str
    unit: str
    theoretical_selected: Decimal
    theoretical_all: Decimal
    purchased: Decimal
    sale_withdrawn: Decimal
    sale_returned: Decimal
    waste: Decimal
    shortage: Decimal
    adjustment: Decimal
    opening: Decimal
    remaining: Decimal
    recipe_gap: Decimal
    unexplained: Decimal
    status: str


@dataclass
class MealConsumptionReport:
    meals: list[MealSaleRow] = field(default_factory=list)
    ingredients: list[IngredientRow] = field(default_factory=list)
    meal_qty_total: Decimal = Decimal("0")
    meal_revenue_total: Decimal = Decimal("0")
    invoice_count: int = 0
    flagged_count: int = 0
    category_id: int | None = None
    product_id: int | None = None
    warnings: list[str] = field(default_factory=list)


def _selected_product_ids(
    db: Session, *, category_id: int | None, product_id: int | None
) -> set[int] | None:
    if product_id:
        return {int(product_id)}
    if not category_id:
        return None
    cat_ids = category_subtree_ids(db, int(category_id))
    if not cat_ids:
        return set()
    ids = db.scalars(
        select(Product.id).where(Product.category_id.in_(cat_ids))
    ).all()
    return {int(pid) for pid in ids}


def _add_needs(target: dict[int, Decimal], needs: dict[int, Decimal], sign: Decimal) -> None:
    for pid, qty in needs.items():
        target[int(pid)] = target.get(int(pid), Decimal("0")) + (sign * _q(qty))


def _expand_pairs(
    db: Session,
    pairs: list[tuple[int | None, Decimal]],
    *,
    include_packaging: bool,
    warnings: list[str],
) -> dict[int, Decimal]:
    try:
        return merge_line_requirements(
            db, pairs, include_packaging=include_packaging
        )
    except BomExplosionError as exc:
        warnings.append(str(exc))
        return {}


def _status_for(
    row_unexplained: Decimal,
    recipe_gap: Decimal,
    waste: Decimal,
    shortage: Decimal,
    remaining: Decimal,
    adjustment: Decimal,
) -> str:
    if abs(row_unexplained) > TOL or abs(recipe_gap) > TOL:
        return "خلل استهلاك"
    if waste > TOL or shortage > TOL:
        return "هالك مسجّل"
    if adjustment < -TOL:
        return "تسوية نقص"
    if remaining < -TOL:
        return "رصيد سالب"
    return "متسق"


def build_meal_consumption_report(
    db: Session,
    start: datetime,
    end: datetime,
    *,
    category_id: int | None = None,
    product_id: int | None = None,
    q: str | None = None,
) -> MealConsumptionReport:
    s0, s1 = _range_utc(start, end)
    selected = _selected_product_ids(db, category_id=category_id, product_id=product_id)
    needle = (q or "").strip()
    if needle:
        from modules.reporting.meal_trace import meal_ids_matching_search

        matched = meal_ids_matching_search(
            db, needle, category_id=category_id, product_id=product_id
        )
        selected = matched if selected is None else (selected & matched)
    warnings: list[str] = []

    sales = list(
        db.scalars(
            select(Sale)
            .where(_sale_in_period(s0, s1))
            .options(selectinload(Sale.lines))
        ).all()
    )
    returns = list(
        db.scalars(
            select(SaleReturn)
            .where(
                SaleReturn.status == SaleReturnStatus.POSTED,
                SaleReturn.created_at >= s0,
                SaleReturn.created_at < s1,
            )
            .options(selectinload(SaleReturn.lines), selectinload(SaleReturn.sale))
        ).all()
    )

    sold_qty: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    sold_rev: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    sold_invoices: dict[int, set[int]] = defaultdict(set)
    selected_invoices: set[int] = set()
    theoretical_selected: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    theoretical_all: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    sold_all_pack: dict[bool, dict[int, Decimal]] = {
        False: defaultdict(lambda: Decimal("0")),
        True: defaultdict(lambda: Decimal("0")),
    }
    sold_selected_pack: dict[bool, dict[int, Decimal]] = {
        False: defaultdict(lambda: Decimal("0")),
        True: defaultdict(lambda: Decimal("0")),
    }

    for sale in sales:
        packaging = sale_requires_packaging(sale)
        for line in sale.lines:
            qty = _q(line.quantity)
            if qty <= 0:
                continue
            pid = int(line.product_id)
            sold_all_pack[packaging][pid] += qty
            in_scope = selected is None or pid in selected
            if not in_scope:
                continue
            sold_selected_pack[packaging][pid] += qty
            sold_qty[pid] += qty
            sold_rev[pid] += Decimal(str(line.line_total or 0))
            sold_invoices[pid].add(int(sale.id))
            selected_invoices.add(int(sale.id))

    ret_qty: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    ret_rev: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    restock_all_pack: dict[bool, dict[int, Decimal]] = {
        False: defaultdict(lambda: Decimal("0")),
        True: defaultdict(lambda: Decimal("0")),
    }
    restock_selected_pack: dict[bool, dict[int, Decimal]] = {
        False: defaultdict(lambda: Decimal("0")),
        True: defaultdict(lambda: Decimal("0")),
    }
    for ret in returns:
        sale = ret.sale
        packaging = sale_requires_packaging(sale) if sale is not None else False
        for line in ret.lines:
            qty = _q(line.quantity)
            pid = int(line.product_id)
            in_scope = selected is None or pid in selected
            if in_scope:
                ret_qty[pid] += qty
                ret_rev[pid] += Decimal(str(line.line_total or 0))
            if not line.restock or qty <= 0:
                continue
            restock_all_pack[packaging][pid] += qty
            if in_scope:
                restock_selected_pack[packaging][pid] += qty

    for packaging in (False, True):
        _add_needs(
            theoretical_all,
            _expand_pairs(
                db,
                list(sold_all_pack[packaging].items()),
                include_packaging=packaging,
                warnings=warnings,
            ),
            Decimal("1"),
        )
        _add_needs(
            theoretical_selected,
            _expand_pairs(
                db,
                list(sold_selected_pack[packaging].items()),
                include_packaging=packaging,
                warnings=warnings,
            ),
            Decimal("1"),
        )
        _add_needs(
            theoretical_all,
            _expand_pairs(
                db,
                list(restock_all_pack[packaging].items()),
                include_packaging=packaging,
                warnings=warnings,
            ),
            Decimal("-1"),
        )
        _add_needs(
            theoretical_selected,
            _expand_pairs(
                db,
                list(restock_selected_pack[packaging].items()),
                include_packaging=packaging,
                warnings=warnings,
            ),
            Decimal("-1"),
        )

    product_ids = sorted(set(sold_qty) | set(ret_qty))
    products = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    } if product_ids else {}
    cat_ids = {
        int(p.category_id)
        for p in products.values()
        if p.category_id is not None
    }
    cats = {
        int(c.id): c.name_ar
        for c in db.scalars(
            select(ProductCategory).where(ProductCategory.id.in_(cat_ids))
        ).all()
    } if cat_ids else {}

    meals: list[MealSaleRow] = []
    meal_qty_total = Decimal("0")
    meal_revenue_total = Decimal("0")
    for pid in product_ids:
        qty_sold = _q(sold_qty.get(pid, 0))
        qty_returned = _q(ret_qty.get(pid, 0))
        qty_net = _q(qty_sold - qty_returned)
        revenue_net = (sold_rev.get(pid, Decimal("0")) - ret_rev.get(pid, Decimal("0"))).quantize(
            Decimal("0.001")
        )
        if qty_sold == 0 and qty_returned == 0:
            continue
        product = products.get(pid)
        meals.append(
            MealSaleRow(
                product_id=pid,
                name=product.name_ar if product else f"#{pid}",
                category_name=cats.get(int(product.category_id), "—")
                if product and product.category_id
                else "—",
                times_sold=len(sold_invoices.get(pid, set())),
                qty_sold=qty_sold,
                qty_returned=qty_returned,
                qty_net=qty_net,
                revenue_net=revenue_net,
            )
        )
        meal_qty_total += qty_net
        meal_revenue_total += revenue_net
    meals.sort(key=lambda row: (row.qty_net, row.revenue_net), reverse=True)

    ingredient_ids = sorted(
        pid for pid, qty in theoretical_selected.items() if _q(qty) != 0
    )
    ingredients = _ingredient_rows(
        db,
        s0,
        s1,
        ingredient_ids,
        theoretical_selected,
        theoretical_all,
    )
    flagged = sum(1 for row in ingredients if row.status != "متسق")
    return MealConsumptionReport(
        meals=meals,
        ingredients=ingredients,
        meal_qty_total=_q(meal_qty_total),
        meal_revenue_total=meal_revenue_total.quantize(Decimal("0.001")),
        invoice_count=len(selected_invoices),
        flagged_count=flagged,
        category_id=category_id,
        product_id=product_id,
        warnings=warnings,
    )


def _movement_maps(
    db: Session, start: datetime, end: datetime, product_ids: list[int]
) -> tuple[dict[int, dict[str, Decimal]], dict[int, Decimal], dict[int, Decimal]]:
    period: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
    after: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    if not product_ids:
        return period, after, {}
    rows = db.execute(
        select(
            StockMovement.product_id,
            StockMovement.movement_type,
            StockMovement.quantity,
            StockMovement.created_at,
        ).where(
            StockMovement.product_id.in_(product_ids),
            StockMovement.created_at >= start,
        )
    ).all()
    for pid, mtype, qty, created in rows:
        pid = int(pid)
        qty = _q(qty)
        created_utc = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
        created_utc = created_utc.astimezone(timezone.utc)
        if created_utc >= end:
            after[pid] += qty
            continue
        if created_utc < start:
            continue
        key = mtype.value if hasattr(mtype, "value") else str(mtype)
        period[pid][key] += qty
        period[pid]["_all"] += qty
    current_rows = db.execute(
        select(StockBalance.product_id, func.coalesce(func.sum(StockBalance.quantity), 0))
        .where(StockBalance.product_id.in_(product_ids))
        .group_by(StockBalance.product_id)
    ).all()
    current = {int(pid): _q(qty) for pid, qty in current_rows}
    return period, after, current


def _ingredient_rows(
    db: Session,
    start: datetime,
    end: datetime,
    ingredient_ids: list[int],
    theoretical_selected: dict[int, Decimal],
    theoretical_all: dict[int, Decimal],
) -> list[IngredientRow]:
    if not ingredient_ids:
        return []
    products = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(ingredient_ids))).all()
    }
    period, after, current = _movement_maps(db, start, end, ingredient_ids)
    rows: list[IngredientRow] = []
    for pid in ingredient_ids:
        product = products.get(pid)
        cur = current.get(pid, Decimal("0"))
        closing = _q(cur - after.get(pid, Decimal("0")))
        period_delta = _q(period[pid].get("_all", 0))
        opening = _q(closing - period_delta)
        purchased = _q(period[pid].get(StockMovementType.PURCHASE.value, 0))
        sale_signed = _q(period[pid].get(StockMovementType.SALE.value, 0))
        sale_withdrawn = _q(-sale_signed if sale_signed < 0 else Decimal("0"))
        if sale_signed > 0:
            sale_withdrawn = Decimal("0")
        sale_returned = _q(period[pid].get(StockMovementType.SALE_RETURN.value, 0))
        if sale_returned < 0:
            sale_returned = Decimal("0")
        waste_signed = _q(period[pid].get(StockMovementType.WASTE.value, 0))
        shortage_signed = _q(period[pid].get(StockMovementType.SHORTAGE.value, 0))
        adjustment = _q(period[pid].get(StockMovementType.ADJUSTMENT.value, 0))
        waste = _q(-waste_signed if waste_signed < 0 else Decimal("0"))
        shortage = _q(-shortage_signed if shortage_signed < 0 else Decimal("0"))
        theo_sel = _q(max(theoretical_selected.get(pid, Decimal("0")), Decimal("0")))
        theo_all = _q(max(theoretical_all.get(pid, Decimal("0")), Decimal("0")))
        actual_net = _q(sale_withdrawn - sale_returned)
        recipe_gap = _q(actual_net - theo_all)
        unexplained = recipe_gap
        status = _status_for(
            unexplained, recipe_gap, waste, shortage, closing, adjustment
        )
        rows.append(
            IngredientRow(
                product_id=pid,
                name=product.name_ar if product else f"#{pid}",
                unit=product.unit if product else "",
                theoretical_selected=theo_sel,
                theoretical_all=theo_all,
                purchased=purchased,
                sale_withdrawn=sale_withdrawn,
                sale_returned=sale_returned,
                waste=waste,
                shortage=shortage,
                adjustment=adjustment,
                opening=opening,
                remaining=closing,
                recipe_gap=recipe_gap,
                unexplained=unexplained,
                status=status,
            )
        )
    rows.sort(key=lambda row: (row.status == "متسق", row.name))
    return rows


def meal_consumption_export_sheets(report: MealConsumptionReport) -> list[SheetSpec]:
    meal_rows = [
        [
            row.name,
            row.category_name,
            row.times_sold,
            row.qty_sold,
            row.qty_returned,
            row.qty_net,
            row.revenue_net,
        ]
        for row in report.meals
    ]
    ingredient_rows = [
        [
            row.name,
            row.unit,
            row.theoretical_selected,
            row.theoretical_all,
            row.purchased,
            row.sale_withdrawn,
            row.sale_returned,
            row.waste,
            row.shortage,
            row.adjustment,
            row.opening,
            row.remaining,
            row.recipe_gap,
            row.unexplained,
            row.status,
        ]
        for row in report.ingredients
    ]
    return [
        SheetSpec(
            name="مبيعات الوجبات",
            headers=[
                "الوجبة",
                "القسم",
                "مرات البيع",
                "الكمية المباعة",
                "المرتجع",
                "الصافي",
                "الإيراد",
            ],
            rows=meal_rows,
        ),
        SheetSpec(
            name="استهلاك المخزون",
            headers=[
                "المكوّن",
                "الوحدة",
                "استهلاك الوجبات المختارة",
                "استهلاك كل المبيعات",
                "مشتريات الفترة",
                "سحب البيع",
                "مرتجع البيع",
                "هالك",
                "نقص",
                "تسوية",
                "افتتاحي",
                "المتبقي",
                "فرق الوصفة",
                "غير مفسّر",
                "الحالة",
            ],
            rows=ingredient_rows,
        ),
    ]

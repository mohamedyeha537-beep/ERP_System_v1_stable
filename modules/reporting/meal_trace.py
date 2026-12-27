"""بحث وجبة وتتبع مبيعاتها ومشتريات مكوّناتها خلال فترة."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.bom_explosion import BomExplosionError, expand_bom_requirements
from modules.catalog.models import Product, ProductKind
from modules.inventory.models import StockMovement, StockMovementType
from modules.payments.models import Purchase, PurchaseLine
from modules.refunds.models import SaleReturn, SaleReturnLine, SaleReturnStatus
from modules.reporting.meal_consumption import category_subtree_ids
from modules.reporting.queries import _range_utc, _sale_in_period
from modules.sales.models import Sale, SaleLine

QTY = Decimal("0.0001")
MONEY = Decimal("0.001")


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(QTY)


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(MONEY)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass
class MealRecipeRow:
    product_id: int
    name: str
    unit: str
    qty_per_meal: Decimal
    qty_consumed: Decimal
    qty_purchased: Decimal


@dataclass
class MealSaleDetail:
    sale_id: int
    sold_at: datetime
    quantity: Decimal
    line_total: Decimal
    returned_qty: Decimal


@dataclass
class MealPurchaseDetail:
    product_id: int
    product_name: str
    unit: str
    purchased_at: datetime
    quantity: Decimal
    line_total: Decimal | None
    purchase_id: int | None
    supplier: str
    reference: str
    source: str


@dataclass
class MealTrace:
    product_id: int
    meal_name: str
    times_sold: int = 0
    qty_sold: Decimal = Decimal("0")
    qty_returned: Decimal = Decimal("0")
    qty_net: Decimal = Decimal("0")
    revenue_net: Decimal = Decimal("0")
    recipe: list[MealRecipeRow] = field(default_factory=list)
    sales: list[MealSaleDetail] = field(default_factory=list)
    purchases: list[MealPurchaseDetail] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def meal_ids_matching_search(
    db: Session,
    q: str,
    *,
    category_id: int | None = None,
    product_id: int | None = None,
) -> set[int]:
    needle = (q or "").strip()
    stmt = select(Product.id, Product.name_ar).where(
        Product.kind == ProductKind.FINAL_SELLABLE
    )
    if product_id:
        stmt = stmt.where(Product.id == int(product_id))
    elif category_id:
        stmt = stmt.where(
            Product.category_id.in_(category_subtree_ids(db, int(category_id)))
        )
    rows = db.execute(stmt).all()
    if not needle:
        return {int(pid) for pid, _name in rows}
    return {
        int(pid)
        for pid, name in rows
        if needle in str(name or "")
    }


def build_meal_trace(
    db: Session, start: datetime, end: datetime, product_id: int
) -> MealTrace:
    product = db.get(Product, int(product_id))
    if product is None:
        return MealTrace(product_id=int(product_id), meal_name="—", warnings=["الوجبة غير موجودة."])

    s0, s1 = _range_utc(start, end)
    trace = MealTrace(product_id=int(product.id), meal_name=str(product.name_ar or f"#{product.id}"))
    sales = list(
        db.scalars(
            select(Sale)
            .join(SaleLine, SaleLine.sale_id == Sale.id)
            .where(_sale_in_period(s0, s1), SaleLine.product_id == int(product.id))
            .options(selectinload(Sale.lines))
        ).unique().all()
    )
    sold_by_sale: dict[int, Decimal] = {}
    revenue = Decimal("0")
    qty_sold = Decimal("0")
    sale_times: dict[int, datetime] = {}
    for sale in sales:
        qty = Decimal("0")
        amount = Decimal("0")
        for line in sale.lines:
            if int(line.product_id) != int(product.id):
                continue
            qty += _q(line.quantity)
            amount += _money(line.line_total)
        if qty <= 0:
            continue
        sold_by_sale[int(sale.id)] = qty
        qty_sold += qty
        revenue += amount
        sale_times[int(sale.id)] = sale.created_at

    returned_by_sale: dict[int, Decimal] = {}
    qty_returned = Decimal("0")
    ret_rev = Decimal("0")
    returns = list(
        db.scalars(
            select(SaleReturn)
            .where(
                SaleReturn.status == SaleReturnStatus.POSTED,
                SaleReturn.created_at >= s0,
                SaleReturn.created_at < s1,
            )
            .options(selectinload(SaleReturn.lines))
        ).all()
    )
    for ret in returns:
        for line in ret.lines:
            if int(line.product_id) != int(product.id):
                continue
            qty = _q(line.quantity)
            returned_by_sale[int(ret.original_sale_id)] = (
                returned_by_sale.get(int(ret.original_sale_id), Decimal("0")) + qty
            )
            qty_returned += qty
            ret_rev += _money(line.line_total)

    trace.times_sold = len(sold_by_sale)
    trace.qty_sold = _q(qty_sold)
    trace.qty_returned = _q(qty_returned)
    trace.qty_net = _q(qty_sold - qty_returned)
    trace.revenue_net = _money(revenue - ret_rev)
    trace.sales = [
        MealSaleDetail(
            sale_id=sale_id,
            sold_at=sale_times[sale_id],
            quantity=qty,
            line_total=_money(
                sum(
                    (
                        _money(line.line_total)
                        for sale in sales
                        if int(sale.id) == sale_id
                        for line in sale.lines
                        if int(line.product_id) == int(product.id)
                    ),
                    Decimal("0"),
                )
            ),
            returned_qty=_q(returned_by_sale.get(sale_id, 0)),
        )
        for sale_id, qty in sorted(sold_by_sale.items())
    ]

    recipe_needs: dict[int, Decimal] = {}
    try:
        recipe_needs = expand_bom_requirements(
            db, int(product.id), Decimal("1"), include_packaging=False
        )
    except BomExplosionError as exc:
        trace.warnings.append(str(exc))
    component_ids = sorted(int(pid) for pid in recipe_needs)
    components = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(component_ids))).all()
    } if component_ids else {}

    trace.purchases = _purchase_details(db, s0, s1, component_ids, components)
    purchased_by_product: dict[int, Decimal] = {}
    for row in trace.purchases:
        purchased_by_product[row.product_id] = (
            purchased_by_product.get(row.product_id, Decimal("0")) + row.quantity
        )
    trace.recipe = [
        MealRecipeRow(
            product_id=pid,
            name=components[pid].name_ar if pid in components else f"#{pid}",
            unit=components[pid].unit if pid in components else "",
            qty_per_meal=_q(recipe_needs.get(pid, 0)),
            qty_consumed=_q(_q(recipe_needs.get(pid, 0)) * trace.qty_net),
            qty_purchased=_q(purchased_by_product.get(pid, 0)),
        )
        for pid in component_ids
    ]
    return trace


def _purchase_details(
    db: Session,
    start: datetime,
    end: datetime,
    component_ids: list[int],
    components: dict[int, Product],
) -> list[MealPurchaseDetail]:
    if not component_ids:
        return []
    rows: list[MealPurchaseDetail] = []
    covered_purchase_ids: set[int] = set()
    line_rows = db.execute(
        select(PurchaseLine, Purchase)
        .join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .where(
            PurchaseLine.product_id.in_(component_ids),
            Purchase.created_at >= start,
            Purchase.created_at < end,
        )
        .order_by(Purchase.created_at, Purchase.id, PurchaseLine.id)
    ).all()
    for line, purchase in line_rows:
        pid = int(line.product_id)
        product = components.get(pid)
        covered_purchase_ids.add(int(purchase.id))
        rows.append(
            MealPurchaseDetail(
                product_id=pid,
                product_name=product.name_ar if product else f"#{pid}",
                unit=(line.unit or (product.unit if product else "")),
                purchased_at=purchase.created_at,
                quantity=_q(line.quantity),
                line_total=_money(line.line_total),
                purchase_id=int(purchase.id),
                supplier=str(purchase.supplier or "—"),
                reference=str(purchase.supplier_invoice_ref or purchase.receipt_batch_no or f"#{purchase.id}"),
                source="فاتورة شراء",
            )
        )

    movements = list(
        db.scalars(
            select(StockMovement)
            .where(
                StockMovement.product_id.in_(component_ids),
                StockMovement.movement_type == StockMovementType.PURCHASE,
                StockMovement.created_at >= start,
                StockMovement.created_at < end,
            )
            .order_by(StockMovement.created_at, StockMovement.id)
        ).all()
    )
    for movement in movements:
        if movement.purchase_id and int(movement.purchase_id) in covered_purchase_ids:
            continue
        pid = int(movement.product_id)
        product = components.get(pid)
        qty = _q(movement.quantity)
        if qty <= 0:
            continue
        rows.append(
            MealPurchaseDetail(
                product_id=pid,
                product_name=product.name_ar if product else f"#{pid}",
                unit=product.unit if product else "",
                purchased_at=movement.created_at,
                quantity=qty,
                line_total=None,
                purchase_id=int(movement.purchase_id) if movement.purchase_id else None,
                supplier="—",
                reference=str(movement.note or "حركة شراء مخزون"),
                source="حركة مخزون",
            )
        )
    rows.sort(key=lambda row: (_utc(row.purchased_at), row.product_name, row.purchase_id or 0))
    return rows

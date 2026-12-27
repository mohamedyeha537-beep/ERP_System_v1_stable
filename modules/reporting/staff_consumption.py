"""تقرير تكلفة استهلاك وجبات ومشروبات الموظفين."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import Product
from modules.catalog.staff_consumption import (
    STAFF_COFFEE_NAME,
    STAFF_COFFEE_SKU,
    STAFF_MEAL_NAME,
    STAFF_MEAL_SKU,
    product_is_staff_consumption,
    staff_line_cost,
)
from modules.refunds.models import SaleReturn, SaleReturnLine, SaleReturnStatus
from modules.reporting.queries import _range_utc, _sale_in_period
from modules.sales.models import Sale, SaleLine

ZERO_QTY = Decimal("0.0000")
ZERO_MONEY = Decimal("0.000")


@dataclass
class StaffConsumptionRow:
    sale_id: int
    sold_at: datetime | None
    product_name: str
    quantity: Decimal
    unit_cost: Decimal
    line_cost: Decimal


@dataclass
class StaffConsumptionReport:
    invoice_count: int = 0
    meal_qty: Decimal = ZERO_QTY
    coffee_qty: Decimal = ZERO_QTY
    meal_cost: Decimal = ZERO_MONEY
    coffee_cost: Decimal = ZERO_MONEY
    total_qty: Decimal = ZERO_QTY
    total_cost: Decimal = ZERO_MONEY
    rows: list[StaffConsumptionRow] = field(default_factory=list)


def _returned_qty_map(db: Session, sale_ids: list[int]) -> dict[int, Decimal]:
    if not sale_ids:
        return {}
    rows = db.execute(
        select(
            SaleReturnLine.sale_line_id,
            func.coalesce(func.sum(SaleReturnLine.quantity), 0),
        )
        .join(SaleReturn, SaleReturn.id == SaleReturnLine.sale_return_id)
        .where(
            SaleReturn.original_sale_id.in_(sale_ids),
            SaleReturn.status == SaleReturnStatus.POSTED,
        )
        .group_by(SaleReturnLine.sale_line_id)
    ).all()
    return {int(line_id): Decimal(str(qty or 0)) for line_id, qty in rows}


def build_staff_consumption_report(
    db: Session, start: datetime, end: datetime
) -> StaffConsumptionReport:
    s0, s1 = _range_utc(start, end)
    sales = list(
        db.scalars(
            select(Sale)
            .where(_sale_in_period(s0, s1))
            .options(selectinload(Sale.lines).selectinload(SaleLine.product))
            .order_by(Sale.id.desc())
        ).all()
    )
    returned = _returned_qty_map(db, [int(sale.id) for sale in sales])
    report = StaffConsumptionReport()
    sale_ids: set[int] = set()
    for sale in sales:
        sale_hit = False
        for line in sale.lines or []:
            product = line.product
            if product is None and line.product_id:
                product = db.get(Product, int(line.product_id))
            if not product_is_staff_consumption(product):
                continue
            sold_qty = Decimal(str(line.quantity or 0)).quantize(Decimal("0.0001"))
            qty = (sold_qty - returned.get(int(line.id), Decimal("0"))).quantize(
                Decimal("0.0001")
            )
            if qty <= 0:
                continue
            unit = Decimal(str(line.unit_price or 0)).quantize(Decimal("0.001"))
            cost = staff_line_cost(qty, unit)
            sku = (product.sku or "").strip() if product is not None else ""
            name = (product.name_ar or "").strip() if product is not None else ""
            if sku == STAFF_MEAL_SKU:
                name = name or STAFF_MEAL_NAME
            elif sku == STAFF_COFFEE_SKU:
                name = name or STAFF_COFFEE_NAME
            report.rows.append(
                StaffConsumptionRow(
                    sale_id=int(sale.id),
                    sold_at=sale.created_at,
                    product_name=name,
                    quantity=qty,
                    unit_cost=unit,
                    line_cost=cost,
                )
            )
            report.total_qty = (report.total_qty + qty).quantize(Decimal("0.0001"))
            report.total_cost = (report.total_cost + cost).quantize(Decimal("0.001"))
            if sku == STAFF_MEAL_SKU:
                report.meal_qty = (report.meal_qty + qty).quantize(Decimal("0.0001"))
                report.meal_cost = (report.meal_cost + cost).quantize(Decimal("0.001"))
            elif sku == STAFF_COFFEE_SKU:
                report.coffee_qty = (report.coffee_qty + qty).quantize(Decimal("0.0001"))
                report.coffee_cost = (report.coffee_cost + cost).quantize(Decimal("0.001"))
            sale_hit = True
        if sale_hit:
            sale_ids.add(int(sale.id))
    report.invoice_count = len(sale_ids)
    return report

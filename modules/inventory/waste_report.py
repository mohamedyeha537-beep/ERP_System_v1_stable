"""تقرير هالك المخزون — تجميع حركات WASTE مع تكلفة تقديرية."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.catalog.models import Product
from modules.inventory.costing import fallback_unit_cost
from modules.inventory.models import StockMovement, StockMovementType


@dataclass(frozen=True)
class WasteReportLine:
    movement_id: int
    created_at: datetime
    product_id: int
    product_name: str
    warehouse_id: int | None
    quantity: Decimal
    reason_label: str
    note: str | None
    unit_cost: Decimal
    line_cost: Decimal


@dataclass(frozen=True)
class WasteReportSummary:
    date_from: date
    date_to: date
    movement_count: int
    quantity_total: Decimal
    cost_total: Decimal
    by_reason: list[tuple[str, int, Decimal, Decimal]]
    lines: list[WasteReportLine]


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    return start, end


def waste_movements_report(
    db: Session,
    *,
    date_from: date,
    date_to: date,
    warehouse_id: int | None = None,
    reason_label: str | None = None,
    product_id: int | None = None,
    limit: int = 500,
) -> WasteReportSummary:
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    start, _ = _day_bounds(date_from)
    _, end = _day_bounds(date_to)

    q = (
        select(StockMovement)
        .where(
            StockMovement.movement_type == StockMovementType.WASTE,
            StockMovement.created_at >= start,
            StockMovement.created_at < end,
        )
        .order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
    )
    if warehouse_id is not None:
        q = q.where(StockMovement.warehouse_id == int(warehouse_id))
    if product_id is not None:
        q = q.where(StockMovement.product_id == int(product_id))
    reason = (reason_label or "").strip()
    if reason:
        q = q.where(StockMovement.reason_label == reason)

    movements = list(db.scalars(q.limit(max(1, min(limit, 2000)))).all())
    from modules.reporting.queries import avg_unit_cost_per_product

    avg_costs = avg_unit_cost_per_product(db)
    lines: list[WasteReportLine] = []
    qty_total = Decimal("0")
    cost_total = Decimal("0")
    reason_agg: dict[str, list] = {}

    for mv in movements:
        qty = abs(Decimal(str(mv.quantity or 0))).quantize(Decimal("0.001"))
        unit = fallback_unit_cost(
            db,
            int(mv.product_id),
            warehouse_id=mv.warehouse_id,
            avg_costs=avg_costs,
        ).quantize(Decimal("0.001"))
        line_cost = (qty * unit).quantize(Decimal("0.001"))
        prod = db.get(Product, int(mv.product_id))
        pname = (prod.name_ar if prod else "") or f"#{mv.product_id}"
        rlabel = (mv.reason_label or "").strip() or "بدون سبب"
        lines.append(
            WasteReportLine(
                movement_id=int(mv.id),
                created_at=mv.created_at,
                product_id=int(mv.product_id),
                product_name=pname,
                warehouse_id=mv.warehouse_id,
                quantity=qty,
                reason_label=rlabel,
                note=mv.note,
                unit_cost=unit,
                line_cost=line_cost,
            )
        )
        qty_total += qty
        cost_total += line_cost
        bucket = reason_agg.setdefault(rlabel, [0, Decimal("0"), Decimal("0")])
        bucket[0] += 1
        bucket[1] += qty
        bucket[2] += line_cost

    by_reason = [
        (k, int(v[0]), Decimal(str(v[1])).quantize(Decimal("0.001")), Decimal(str(v[2])).quantize(Decimal("0.001")))
        for k, v in sorted(reason_agg.items(), key=lambda x: x[0])
    ]
    return WasteReportSummary(
        date_from=date_from,
        date_to=date_to,
        movement_count=len(lines),
        quantity_total=qty_total.quantize(Decimal("0.001")),
        cost_total=cost_total.quantize(Decimal("0.001")),
        by_reason=by_reason,
        lines=lines,
    )


def apply_waste_lines(
    db: Session,
    *,
    lines: list[dict],
    user_id: int | None,
    warehouse_id: int | None,
) -> list:
    """يسجّل عدة أسطر هالك عبر apply_waste. كل عنصر: product_id, quantity, reason, note?"""
    from modules.inventory.product_ledger import LedgerError, apply_waste

    out = []
    for raw in lines:
        pid = int(raw["product_id"])
        qty = Decimal(str(raw["quantity"]))
        reason = str(raw.get("reason") or "").strip()
        note = str(raw.get("note") or "").strip() or None
        if qty <= 0:
            raise LedgerError("كمية الهدر يجب أن تكون أكبر من صفر.")
        if not reason:
            raise LedgerError("اختر سبب الهدر لكل سطر.")
        mv = apply_waste(
            db,
            product_id=pid,
            warehouse_id=warehouse_id,
            quantity=qty,
            reason_label=reason,
            user_id=user_id,
            extra_note=note,
        )
        out.append(mv)
    return out

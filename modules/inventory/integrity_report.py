"""تقرير انحرافات يومي — هدر، زيادات جرد، تحويلات معلّقة."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.inventory.models import StockMovement, StockMovementType


@dataclass
class IntegrityDaySummary:
    day: date
    waste_count: int
    waste_qty: Decimal
    count_gain_count: int
    count_gain_qty: Decimal
    shortage_count: int
    shortage_qty: Decimal
    pending_transfers: int


def daily_integrity_summary(
    db: Session, *, day: date | None = None
) -> IntegrityDaySummary:
    target = day or datetime.now(timezone.utc).date()
    start = datetime(target.year, target.month, target.day, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    def _agg(mt: StockMovementType) -> tuple[int, Decimal]:
        row = db.execute(
            select(
                func.count(StockMovement.id),
                func.coalesce(func.sum(StockMovement.quantity), 0),
            ).where(
                StockMovement.movement_type == mt,
                StockMovement.created_at >= start,
                StockMovement.created_at < end,
            )
        ).one()
        return int(row[0] or 0), Decimal(str(row[1] or 0))

    waste_n, waste_q = _agg(StockMovementType.WASTE)
    short_n, short_q = _agg(StockMovementType.SHORTAGE)

    # زيادات جرد = ADJUSTMENT موجبة مع reason زيادة جرد أو note يحتوي جرد
    gain_rows = list(
        db.scalars(
            select(StockMovement).where(
                StockMovement.movement_type == StockMovementType.ADJUSTMENT,
                StockMovement.quantity > 0,
                StockMovement.created_at >= start,
                StockMovement.created_at < end,
            )
        ).all()
    )
    gain_n = 0
    gain_q = Decimal("0")
    for mv in gain_rows:
        label = (mv.reason_label or "") + " " + (mv.note or "")
        if "جرد" in label or "زيادة" in label:
            gain_n += 1
            gain_q += Decimal(str(mv.quantity or 0))

    pending = 0
    try:
        from modules.inventory.models import WarehouseTransfer, WarehouseTransferStatus

        pending = int(
            db.scalar(
                select(func.count(WarehouseTransfer.id)).where(
                    WarehouseTransfer.status == WarehouseTransferStatus.PENDING
                )
            )
            or 0
        )
    except Exception:  # noqa: BLE001
        pending = 0

    return IntegrityDaySummary(
        day=target,
        waste_count=waste_n,
        waste_qty=abs(waste_q),
        count_gain_count=gain_n,
        count_gain_qty=gain_q,
        shortage_count=short_n,
        shortage_qty=abs(short_q),
        pending_transfers=pending,
    )

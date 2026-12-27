"""تحذير: صنف يُشترى أكثر من مرة ولا يخرج بنفس الكمية في فواتير البيع."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modules.catalog.bom_explosion import BomExplosionError, expand_bom_requirements
from modules.catalog.models import Product
from modules.inventory.models import StockBalance, StockMovement, StockMovementType
from modules.payments.models import Purchase, PurchaseKind, PurchaseLine
from modules.refunds.models import SaleReturn, SaleReturnLine, SaleReturnStatus
from modules.reporting.queries import _sale_in_period
from modules.sales.models import Sale, SaleLine
from modules.settings.service import get_bool, get_setting, set_setting

log = logging.getLogger("inventory.purchase_sales_alert")

ALERT_PHONE_SETTING = "purchase_sales_alert_phone"
ALERT_SENT_SETTING = "purchase_sales_alert_sent"
DEFAULT_ALERT_PHONE = "0917122552"
QTY = Decimal("0.0001")
TOL = Decimal("0.0001")
COOLDOWN = timedelta(hours=24)
FALLBACK_LOOKBACK = timedelta(days=30)


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(QTY)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class PurchaseSalesGap:
    product_id: int
    name: str
    unit: str
    purchase_count: int
    purchased_qty: Decimal
    sold_qty: Decimal
    unaccounted_qty: Decimal


def resolve_alert_phone(db: Session) -> str:
    raw = (get_setting(db, ALERT_PHONE_SETTING, "") or "").strip()
    if raw:
        return raw
    return DEFAULT_ALERT_PHONE


def save_alert_phone(db: Session, raw: str) -> str:
    from modules.customers.service import CustomersError, require_valid_phone

    try:
        phone = require_valid_phone(raw)
    except CustomersError as exc:
        raise ValueError(str(exc)) from exc
    set_setting(db, ALERT_PHONE_SETTING, phone)
    return phone


def alert_period(db: Session) -> tuple[datetime, datetime]:
    from modules.platform.restaurant_accounting import restaurant_accounting_start_datetime

    end = datetime.now(timezone.utc) + timedelta(seconds=1)
    floor = restaurant_accounting_start_datetime(db)
    if floor is not None:
        return _utc(floor), end
    return end - FALLBACK_LOOKBACK, end


def find_repeat_purchase_gaps(
    db: Session,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[PurchaseSalesGap]:
    if start is None or end is None:
        start, end = alert_period(db)
    start, end = _utc(start), _utc(end)
    purchases = _purchase_totals(db, start, end)
    repeated = {
        pid: row for pid, row in purchases.items() if row[0] >= 2 and row[1] > TOL
    }
    if not repeated:
        return []
    sold = _sold_totals(db, start, end)
    waste = _recorded_loss(db, start, end, list(repeated))
    opening, remaining = _stock_bounds(db, start, list(repeated))
    products = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(list(repeated)))).all()
    }
    gaps: list[PurchaseSalesGap] = []
    for pid, (count, purchased) in repeated.items():
        product = products.get(pid)
        name = (product.name_ar if product else "") or f"#{pid}"
        if name.startswith("مغسلة"):
            continue
        sold_qty = _q(sold.get(pid, 0))
        if purchased <= sold_qty + TOL:
            continue
        stock_gain = _q(remaining.get(pid, 0) - opening.get(pid, 0))
        unaccounted = _q(purchased - sold_qty - waste.get(pid, 0) - stock_gain)
        if unaccounted <= TOL:
            continue
        gaps.append(
            PurchaseSalesGap(
                product_id=pid,
                name=name,
                unit=(product.unit if product else "") or "",
                purchase_count=count,
                purchased_qty=_q(purchased),
                sold_qty=sold_qty,
                unaccounted_qty=unaccounted,
            )
        )
    gaps.sort(key=lambda row: (row.unaccounted_qty, row.purchased_qty), reverse=True)
    return gaps


def _purchase_totals(
    db: Session, start: datetime, end: datetime
) -> dict[int, tuple[int, Decimal]]:
    counts: dict[int, set[str]] = {}
    qtys: dict[int, Decimal] = {}
    covered: set[tuple[int, int]] = set()
    rows = db.execute(
        select(PurchaseLine.product_id, PurchaseLine.quantity, Purchase.id)
        .join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .where(
            Purchase.kind == PurchaseKind.INVENTORY,
            PurchaseLine.product_id.is_not(None),
            Purchase.created_at >= start,
            Purchase.created_at < end,
        )
    ).all()
    for pid, qty, purchase_id in rows:
        pid = int(pid)
        counts.setdefault(pid, set()).add(f"p{int(purchase_id)}")
        qtys[pid] = qtys.get(pid, Decimal("0")) + _q(qty)
        covered.add((pid, int(purchase_id)))
    movements = db.execute(
        select(
            StockMovement.product_id,
            StockMovement.quantity,
            StockMovement.purchase_id,
            StockMovement.id,
        ).where(
            StockMovement.movement_type == StockMovementType.PURCHASE,
            StockMovement.created_at >= start,
            StockMovement.created_at < end,
        )
    ).all()
    for pid, qty, purchase_id, movement_id in movements:
        pid = int(pid)
        if purchase_id and (pid, int(purchase_id)) in covered:
            continue
        qty = _q(qty)
        if qty <= 0:
            continue
        key = f"p{int(purchase_id)}" if purchase_id else f"m{int(movement_id)}"
        counts.setdefault(pid, set()).add(key)
        qtys[pid] = qtys.get(pid, Decimal("0")) + qty
    return {pid: (len(keys), _q(qtys.get(pid, 0))) for pid, keys in counts.items()}


def _sold_totals(db: Session, start: datetime, end: datetime) -> dict[int, Decimal]:
    sold: dict[int, Decimal] = {}
    lines = db.execute(
        select(SaleLine.product_id, SaleLine.quantity)
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(_sale_in_period(start, end))
    ).all()
    _add_sale_lines(db, sold, lines, sign=Decimal("1"))
    returns = db.execute(
        select(SaleReturnLine.product_id, SaleReturnLine.quantity)
        .join(SaleReturn, SaleReturn.id == SaleReturnLine.sale_return_id)
        .where(
            SaleReturn.status == SaleReturnStatus.POSTED,
            SaleReturn.created_at >= start,
            SaleReturn.created_at < end,
        )
    ).all()
    _add_sale_lines(db, sold, returns, sign=Decimal("-1"))
    return {pid: _q(qty) for pid, qty in sold.items()}


def _add_sale_lines(db: Session, sold: dict[int, Decimal], lines, *, sign: Decimal) -> None:
    unit_needs: dict[int, dict[int, Decimal]] = {}
    for product_id, qty in lines:
        if product_id is None:
            continue
        qty = _q(qty)
        if qty <= 0:
            continue
        pid = int(product_id)
        if pid not in unit_needs:
            try:
                unit_needs[pid] = expand_bom_requirements(
                    db, pid, Decimal("1"), include_packaging=False
                )
            except BomExplosionError:
                unit_needs[pid] = {}
        needs = unit_needs[pid]
        if pid not in needs:
            sold[pid] = sold.get(pid, Decimal("0")) + (sign * qty)
        for comp_id, need in needs.items():
            sold[int(comp_id)] = sold.get(int(comp_id), Decimal("0")) + (
                sign * _q(_q(need) * qty)
            )


def _recorded_loss(
    db: Session, start: datetime, end: datetime, product_ids: list[int]
) -> dict[int, Decimal]:
    if not product_ids:
        return {}
    rows = db.execute(
        select(StockMovement.product_id, StockMovement.quantity).where(
            StockMovement.product_id.in_(product_ids),
            StockMovement.movement_type.in_(
                (
                    StockMovementType.WASTE,
                    StockMovementType.SHORTAGE,
                    StockMovementType.CONSUMPTION,
                )
            ),
            StockMovement.created_at >= start,
            StockMovement.created_at < end,
        )
    ).all()
    lost: dict[int, Decimal] = {}
    for pid, qty in rows:
        amount = _q(qty)
        if amount >= 0:
            continue
        lost[int(pid)] = lost.get(int(pid), Decimal("0")) + abs(amount)
    return lost


def _stock_bounds(
    db: Session, start: datetime, product_ids: list[int]
) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    remaining_rows = db.execute(
        select(StockBalance.product_id, func.coalesce(func.sum(StockBalance.quantity), 0))
        .where(StockBalance.product_id.in_(product_ids))
        .group_by(StockBalance.product_id)
    ).all()
    remaining = {int(pid): _q(qty) for pid, qty in remaining_rows}
    moved_rows = db.execute(
        select(StockMovement.product_id, func.coalesce(func.sum(StockMovement.quantity), 0))
        .where(
            StockMovement.product_id.in_(product_ids),
            StockMovement.created_at >= start,
        )
        .group_by(StockMovement.product_id)
    ).all()
    moved = {int(pid): _q(qty) for pid, qty in moved_rows}
    opening = {
        pid: _q(remaining.get(pid, 0) - moved.get(pid, 0)) for pid in product_ids
    }
    for pid in product_ids:
        remaining.setdefault(pid, Decimal("0.0000"))
    return opening, remaining


def build_alert_body(gaps: list[PurchaseSalesGap]) -> str:
    lines = [
        "تحذير مشتريات",
        "أصناف اشتُريت أكثر من مرة، ولم تخرج بنفس الكمية في فواتير المبيعات، والفرق غير موجود في المخزون:",
    ]
    for row in gaps[:12]:
        unit = f" {row.unit}" if row.unit else ""
        lines.append(
            f"• {row.name}: شراء {row.purchased_qty}{unit} على {row.purchase_count} فواتير، "
            f"خروج مبيعات {row.sold_qty}{unit}، غير مفسَّر {row.unaccounted_qty}{unit}"
        )
    extra = len(gaps) - 12
    if extra > 0:
        lines.append(f"و{extra} أصناف أخرى.")
    return "\n".join(lines)[:3500]


def _load_sent(db: Session) -> dict[str, dict[str, str]]:
    raw = (get_setting(db, ALERT_SENT_SETTING, "") or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _signature(gap: PurchaseSalesGap) -> str:
    return f"{gap.purchase_count}:{gap.purchased_qty}:{gap.unaccounted_qty}"


def _fresh_gaps(db: Session, gaps: list[PurchaseSalesGap]) -> list[PurchaseSalesGap]:
    sent = _load_sent(db)
    now = datetime.now(timezone.utc)
    fresh: list[PurchaseSalesGap] = []
    for gap in gaps:
        prev = sent.get(str(gap.product_id)) or {}
        if prev.get("sig") != _signature(gap):
            fresh.append(gap)
            continue
        try:
            at = datetime.fromisoformat(str(prev.get("at")))
        except ValueError:
            fresh.append(gap)
            continue
        if now - _utc(at) >= COOLDOWN:
            fresh.append(gap)
    return fresh


def _remember_sent(db: Session, gaps: list[PurchaseSalesGap]) -> None:
    sent = _load_sent(db)
    now = datetime.now(timezone.utc).isoformat()
    updated = dict(sent)
    for gap in gaps:
        updated[str(gap.product_id)] = {"sig": _signature(gap), "at": now}
    set_setting(db, ALERT_SENT_SETTING, json.dumps(updated, ensure_ascii=False))


def _send_whatsapp(db: Session, phone: str, body: str) -> None:
    from modules.messaging.models import MessageChannel
    from modules.messaging.outbox import enqueue_message, send_outbox_item_now
    from modules.messaging.phone_utils import normalize_whatsapp_phone

    cc = (get_setting(db, "messaging_country_code", "218") or "218").strip()
    dest = normalize_whatsapp_phone(phone, country_code=cc)
    if len(dest) < 8:
        log.warning("purchase-sales alert skipped: invalid phone %r", phone)
        return
    row = enqueue_message(
        db,
        body=body,
        channel=MessageChannel.WHATSAPP.value,
        phone=dest,
        event_type="inventory.purchase_sales_gap",
        meta={"kind": "purchase_sales_alert"},
    )
    db.flush()
    send_outbox_item_now(db, row)


def scan_and_notify(db: Session) -> int:
    """يفحص الفجوات ويرسل واتساب للرقم المضبوط. يعيد عدد الأصناف التي أُرسلت."""
    gaps = find_repeat_purchase_gaps(db)
    fresh = _fresh_gaps(db, gaps)
    if not fresh:
        return 0
    if not get_bool(db, "messaging_enabled", False):
        log.info("purchase-sales alert skipped: messaging disabled (%s items)", len(fresh))
        return 0
    phone = resolve_alert_phone(db)
    _send_whatsapp(db, phone, build_alert_body(fresh))
    _remember_sent(db, fresh)
    db.commit()
    return len(fresh)

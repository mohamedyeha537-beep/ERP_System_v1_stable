"""تحميل صفحة تسوية الشقق باستعلامات مجمّعة — بدون N+1 وبدون كتابة."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

SETTLE_OPEN_CHARGE_CAP = 400
UNLINKED_CAP = 40
Q = Decimal("0.001")


@dataclass(frozen=True)
class UnlinkedInvoice:
    sale_id: int
    created_at: object
    outstanding: Decimal


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Q)


def _maps_for_sales(db: Session, sale_ids: list[int]) -> tuple[dict[int, Decimal], dict[int, Decimal], dict[int, Decimal]]:
    if not sale_ids:
        return {}, {}, {}
    from modules.customers.models import LoyaltyTransaction, LoyaltyTxnKind
    from modules.customers.service import points_to_dinars
    from modules.payments.models import SalePayment
    from modules.refunds.models import SaleReturn, SaleReturnStatus

    paid = {
        int(sid): _q(amt)
        for sid, amt in db.execute(
            select(SalePayment.sale_id, func.coalesce(func.sum(SalePayment.amount), 0))
            .where(SalePayment.sale_id.in_(sale_ids))
            .group_by(SalePayment.sale_id)
        ).all()
    }
    returned = {
        int(sid): _q(amt)
        for sid, amt in db.execute(
            select(SaleReturn.original_sale_id, func.coalesce(func.sum(SaleReturn.total), 0))
            .where(
                SaleReturn.original_sale_id.in_(sale_ids),
                SaleReturn.status == SaleReturnStatus.POSTED,
            )
            .group_by(SaleReturn.original_sale_id)
        ).all()
        if sid is not None
    }
    points = {
        int(sid): abs(_q(pts))
        for sid, pts in db.execute(
            select(
                LoyaltyTransaction.sale_id,
                func.coalesce(func.sum(LoyaltyTransaction.points), 0),
            )
            .where(
                LoyaltyTransaction.sale_id.in_(sale_ids),
                LoyaltyTransaction.kind == LoyaltyTxnKind.REDEEM,
            )
            .group_by(LoyaltyTransaction.sale_id)
        ).all()
        if sid is not None
    }
    rate = points_to_dinars(db, Decimal("1")) if points else Decimal("0")
    loyalty = {sid: (pts * rate).quantize(Q) for sid, pts in points.items()}
    return paid, returned, loyalty


def _outstanding(sale, paid: dict, returned: dict, loyalty: dict) -> Decimal:
    if sale is None:
        return Decimal("0")
    sid = int(sale.id)
    remaining = _q(sale.total) - returned.get(sid, Decimal("0"))
    if remaining < 0:
        remaining = Decimal("0")
    due = remaining - paid.get(sid, Decimal("0")) - loyalty.get(sid, Decimal("0"))
    if due < 0:
        return Decimal("0")
    return due.quantize(Q)


def load_settle_index(db: Session):
    """يرجع (charges_by_room, guests_by_room, unlinked, unlinked_total).

    لا يكتب ولا يبني فوليو لكل صف.
    """
    from modules.hotel.breakfast_settle import (
        hotel_breakfast_included_enabled,
        sale_looks_like_hotel_breakfast,
    )

    breakfast_on = hotel_breakfast_included_enabled(db)
    from modules.hotel.models import RoomCharge
    from modules.hotel.service import SettleIndexCharge
    from modules.sales.models import Sale, SaleContext, SaleLine, SaleStatus

    charges = list(
        db.scalars(
            select(RoomCharge)
            .where(RoomCharge.is_settled.is_(False))
            .options(
                selectinload(RoomCharge.room),
                selectinload(RoomCharge.sale)
                .selectinload(Sale.lines)
                .selectinload(SaleLine.product),
            )
            .order_by(RoomCharge.id.desc())
            .limit(SETTLE_OPEN_CHARGE_CAP)
        ).all()
    )
    sale_ids = [int(c.sale_id) for c in charges if c.sale_id]
    laundry_ids: set[int] = set()
    if sale_ids:
        from modules.hotel.booking_models import HotelBookingService

        laundry_ids = {
            int(sid)
            for sid in db.scalars(
                select(HotelBookingService.sale_id).where(
                    HotelBookingService.sale_id.in_(sale_ids),
                    HotelBookingService.service_code == "LAUNDRY",
                )
            ).all()
            if sid
        }
        for c in charges:
            if (c.service_code or "").strip().upper() == "LAUNDRY":
                laundry_ids.add(int(c.sale_id))

    paid, returned, loyalty = _maps_for_sales(db, sale_ids)
    by_room: dict[int, list] = {}
    guests: dict[int, list[str]] = {}
    for rc in charges:
        if int(rc.sale_id) in laundry_ids:
            continue
        sale = rc.sale
        due = _outstanding(sale, paid, returned, loyalty)
        if due <= Decimal("0.0005"):
            continue
        rid = int(rc.room_id)
        name = (rc.guest_name_snapshot or "").strip()
        guests.setdefault(rid, [])
        if name and name not in guests[rid]:
            guests[rid].append(name)
        by_room.setdefault(rid, []).append(
            SettleIndexCharge(
                charge_id=int(rc.id),
                sale_id=int(rc.sale_id),
                outstanding=due,
                guest_name=name,
                booking_id=int(rc.booking_id) if rc.booking_id else None,
                can_settle=rc.booking_id is not None,
                is_breakfast=bool(
                    breakfast_on
                    and sale is not None
                    and sale_looks_like_hotel_breakfast(db, sale)
                ),
            )
        )

    unlinked_sales = list(
        db.scalars(
            select(Sale)
            .where(
                Sale.status == SaleStatus.COMPLETED,
                Sale.context_type == SaleContext.ROOM,
                ~Sale.id.in_(select(RoomCharge.sale_id)),
            )
            .order_by(Sale.id.desc())
            .limit(UNLINKED_CAP)
        ).all()
    )
    u_ids = [int(s.id) for s in unlinked_sales]
    up, ur, ul = _maps_for_sales(db, u_ids)
    unlinked: list[UnlinkedInvoice] = []
    unlinked_total = Decimal("0")
    for sale in unlinked_sales:
        due = _outstanding(sale, up, ur, ul)
        if due <= Decimal("0.0005"):
            continue
        unlinked.append(
            UnlinkedInvoice(sale_id=int(sale.id), created_at=sale.created_at, outstanding=due)
        )
        unlinked_total += due
    return by_room, guests, unlinked, unlinked_total.quantize(Q)

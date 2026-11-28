"""إحصائيات العميل — مشتريات، مديونية، فواتير."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from modules.customers.models import Customer, LoyaltyTransaction, LoyaltyTxnKind
from modules.sales.models import Sale, SaleStatus

Q = Decimal("0.001")


@dataclass
class CustomerStats:
    purchase_count: int
    sales_total: Decimal
    amount_paid: Decimal
    outstanding_debt: Decimal
    wallet_balance: Decimal
    points_balance: Decimal
    visits_count: int
    total_spent_cached: Decimal


def customer_stats(db: Session, customer: Customer) -> CustomerStats:
    """إحصائيات دقيقة لصفحة تفاصيل عميل واحد (قد تكون ثقيلة)."""
    sale_rows = db.execute(
        select(
            func.count(Sale.id),
            func.coalesce(func.sum(Sale.total), 0),
        ).where(
            Sale.customer_id == customer.id,
            Sale.status == SaleStatus.COMPLETED,
        )
    ).one()
    purchase_count = int(sale_rows[0] or 0)
    sales_total = Decimal(str(sale_rows[1] or 0)).quantize(Q)

    from modules.customers.account_balance import (
        folio_covered_sale_ids_for_customer,
        hotel_outstanding_for_customer,
        pos_outstanding_for_customer,
    )

    covered = folio_covered_sale_ids_for_customer(db, customer)
    pos_debt = pos_outstanding_for_customer(
        db, customer, exclude_sale_ids=covered
    )
    hotel_debt = hotel_outstanding_for_customer(db, customer)
    debt = (pos_debt + hotel_debt).quantize(Q)

    return CustomerStats(
        purchase_count=purchase_count,
        sales_total=sales_total,
        amount_paid=Decimal(str(customer.total_spent or 0)).quantize(Q),
        outstanding_debt=debt,
        wallet_balance=Decimal(str(customer.wallet_balance or 0)).quantize(Q),
        points_balance=Decimal(str(customer.points_balance or 0)).quantize(Q),
        visits_count=int(customer.visits_count or 0),
        total_spent_cached=Decimal(str(customer.total_spent or 0)).quantize(Q),
    )


def _sales_agg_by_customer(
    db: Session, customer_ids: list[int]
) -> dict[int, tuple[int, Decimal]]:
    if not customer_ids:
        return {}
    rows = db.execute(
        select(
            Sale.customer_id,
            func.count(Sale.id),
            func.coalesce(func.sum(Sale.total), 0),
        )
        .where(
            Sale.customer_id.in_(customer_ids),
            Sale.status == SaleStatus.COMPLETED,
        )
        .group_by(Sale.customer_id)
    ).all()
    return {
        int(cid): (int(cnt or 0), Decimal(str(total or 0)).quantize(Q))
        for cid, cnt, total in rows
        if cid is not None
    }


def _laundry_sale_ids_with_booking(db: Session, sale_ids: list[int]) -> set[int]:
    """فواتير مغسلة مربوطة بحجز — تُستبعد من ذمم المطعم (نفس منطق receivables)."""
    if not sale_ids:
        return set()
    out: set[int] = set()
    try:
        from modules.hotel.booking_models import HotelBookingService

        rows = db.execute(
            select(HotelBookingService.sale_id, HotelBookingService.service_code).where(
                HotelBookingService.sale_id.in_(sale_ids)
            )
        ).all()
        for sid, code in rows:
            if sid is None:
                continue
            if (str(code or "").strip().upper() == "LAUNDRY"):
                out.add(int(sid))
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.hotel.models import RoomCharge

        rows = db.execute(
            select(RoomCharge.sale_id, RoomCharge.service_code).where(
                RoomCharge.sale_id.in_(sale_ids)
            )
        ).all()
        for sid, code in rows:
            if sid is None:
                continue
            if (str(code or "").strip().upper() == "LAUNDRY"):
                out.add(int(sid))
    except Exception:  # noqa: BLE001
        pass
    return out


def _redeem_points_by_sale(
    db: Session, sale_ids: list[int]
) -> dict[int, Decimal]:
    if not sale_ids:
        return {}
    rows = db.execute(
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
    out: dict[int, Decimal] = {}
    for sid, pts in rows:
        if sid is None:
            continue
        out[int(sid)] = abs(Decimal(str(pts or 0))).quantize(Q)
    return out


def _pos_debt_by_customer_ids(
    db: Session, customer_ids: set[int]
) -> dict[int, Decimal]:
    """ذمم POS مجمّعة بعدد محدود من الاستعلامات — بدون مسح كل المبيعات."""
    if not customer_ids:
        return {}
    from modules.payments.models import SalePayment
    from modules.refunds.models import SaleReturn, SaleReturnStatus

    id_list = list(customer_ids)
    out: dict[int, Decimal] = {cid: Decimal("0") for cid in customer_ids}

    sales = db.execute(
        select(Sale.id, Sale.customer_id, Sale.total, Sale.booking_id).where(
            Sale.customer_id.in_(id_list),
            Sale.status == SaleStatus.COMPLETED,
        )
    ).all()
    if not sales:
        return out

    sale_ids = [int(r[0]) for r in sales]
    paid_sq = {
        int(sid): Decimal(str(paid or 0)).quantize(Q)
        for sid, paid in db.execute(
            select(
                SalePayment.sale_id,
                func.coalesce(func.sum(SalePayment.amount), 0),
            )
            .where(SalePayment.sale_id.in_(sale_ids))
            .group_by(SalePayment.sale_id)
        ).all()
        if sid is not None
    }
    ret_sq = {
        int(sid): Decimal(str(ret or 0)).quantize(Q)
        for sid, ret in db.execute(
            select(
                SaleReturn.original_sale_id,
                func.coalesce(func.sum(SaleReturn.total), 0),
            )
            .where(
                SaleReturn.original_sale_id.in_(sale_ids),
                SaleReturn.status == SaleReturnStatus.POSTED,
            )
            .group_by(SaleReturn.original_sale_id)
        ).all()
        if sid is not None
    }
    redeem_pts = _redeem_points_by_sale(db, sale_ids)
    from modules.customers.service import points_to_dinars

    # تحويل النقاط مرة واحدة لكل قيمة فريدة تقريباً — إعدادات الولاء ثابتة لكل طلب
    laundry_skip = _laundry_sale_ids_with_booking(
        db, [int(sid) for sid, _, _, bid in sales if bid is not None]
    )
    # فاتورة مربوطة بحجز العميل داخلة في الفوليو (حتى لو سُدّدت من إيصالات الشقة).
    booking_owners = _booking_owners_by_id(
        db, [int(bid) for _, _, _, bid in sales if bid is not None]
    )

    for sid, cid, total, booking_id in sales:
        sid_i = int(sid)
        cid_i = int(cid)
        if booking_id is not None and sid_i in laundry_skip:
            continue
        if booking_id is not None and cid_i in booking_owners.get(int(booking_id), ()):
            continue
        net = Decimal(str(total or 0)) - ret_sq.get(sid_i, Decimal("0"))
        if net < 0:
            net = Decimal("0")
        paid = paid_sq.get(sid_i, Decimal("0"))
        pts = redeem_pts.get(sid_i, Decimal("0"))
        loyalty = (
            points_to_dinars(db, pts).quantize(Q) if pts > 0 else Decimal("0")
        )
        outstanding = (net - paid - loyalty).quantize(Q)
        if outstanding > 0:
            out[cid_i] = (out[cid_i] + outstanding).quantize(Q)
    return out


def _booking_owners_by_id(
    db: Session, booking_ids: list[int]
) -> dict[int, set[int]]:
    """حجز → العملاء المالكون (نزيل أو شركة)، بدين مفتوح أو بدونه."""
    if not booking_ids:
        return {}
    from modules.hotel.booking_models import HotelBooking

    rows = db.execute(
        select(
            HotelBooking.id,
            HotelBooking.customer_id,
            HotelBooking.company_customer_id,
        ).where(HotelBooking.id.in_(booking_ids))
    ).all()
    out: dict[int, set[int]] = {}
    for bid, cid, cocid in rows:
        owners: set[int] = set()
        if cid is not None:
            owners.add(int(cid))
        if cocid is not None:
            owners.add(int(cocid))
        if owners:
            out[int(bid)] = owners
    return out


def customer_stats_bulk(
    db: Session, customer_ids: list[int], *, customers: list[Customer] | None = None
) -> dict[int, CustomerStats]:
    """إحصائيات مجمّعة لمعرّفات عملاء — عدد استعلامات ثابت تقريباً."""
    if not customer_ids and not customers:
        return {}
    if customers is None:
        if not customer_ids:
            return {}
        customers = list(
            db.scalars(select(Customer).where(Customer.id.in_(customer_ids))).all()
        )
    return customer_stats_map_for_list(db, customers)


def _folio_debt_for_listed_customers(
    db: Session, customers: list[Customer]
) -> dict[int, Decimal]:
    """مديونية الفندق في القائمة = فوليو الحجوزات، نفس رقم الفاتورة."""
    if not customers:
        return {}
    from modules.customers.account_balance import hotel_outstanding_for_customer
    from modules.hotel.booking_models import BookingStatus, HotelBooking

    ids = [int(c.id) for c in customers]
    id_set = set(ids)
    owner_rows = db.execute(
        select(HotelBooking.customer_id, HotelBooking.company_customer_id).where(
            HotelBooking.booking_status.notin_(
                (
                    BookingStatus.CANCELLED,
                    BookingStatus.NO_SHOW,
                    BookingStatus.LATE_CANCELLATION,
                )
            ),
            or_(
                HotelBooking.customer_id.in_(ids),
                HotelBooking.company_customer_id.in_(ids),
            ),
        )
    ).all()
    with_bookings: set[int] = set()
    for cid, cocid in owner_rows:
        if cid is not None and int(cid) in id_set:
            with_bookings.add(int(cid))
        if cocid is not None and int(cocid) in id_set:
            with_bookings.add(int(cocid))
    by_id = {int(c.id): c for c in customers}
    out = {cid: Decimal("0") for cid in ids}
    for cid in with_bookings:
        out[cid] = hotel_outstanding_for_customer(db, by_id[cid])
    return out


def customer_stats_map_for_list(
    db: Session, customers: list[Customer]
) -> dict[int, CustomerStats]:
    """قائمة العملاء: فواتير المطعم خارج الحجوزات + فوليو الفندق (نفس الفاتورة)."""
    if not customers:
        return {}
    ids = [int(c.id) for c in customers]
    id_set = set(ids)
    sales = _sales_agg_by_customer(db, ids)
    pos_debt = _pos_debt_by_customer_ids(db, id_set)
    hotel_debt = _folio_debt_for_listed_customers(db, customers)

    out: dict[int, CustomerStats] = {}
    for c in customers:
        cid = int(c.id)
        pc, stotal = sales.get(cid, (0, Decimal("0")))
        debt = (
            pos_debt.get(cid, Decimal("0")) + hotel_debt.get(cid, Decimal("0"))
        ).quantize(Q)
        out[cid] = CustomerStats(
            purchase_count=pc,
            sales_total=stotal,
            amount_paid=Decimal(str(c.total_spent or 0)).quantize(Q),
            outstanding_debt=debt,
            wallet_balance=Decimal(str(c.wallet_balance or 0)).quantize(Q),
            points_balance=Decimal(str(c.points_balance or 0)).quantize(Q),
            visits_count=int(c.visits_count or 0),
            total_spent_cached=Decimal(str(c.total_spent or 0)).quantize(Q),
        )
    return out


def list_customer_sales(db: Session, customer_id: int, *, limit: int = 50) -> list[Sale]:
    return list(
        db.scalars(
            select(Sale)
            .where(Sale.customer_id == customer_id, Sale.status == SaleStatus.COMPLETED)
            .order_by(Sale.id.desc())
            .limit(limit)
        ).all()
    )

"""تحميل صفحة تسوية الشقق باستعلامات مجمّعة — بدون N+1 وبدون كتابة."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, load_only

_BATCH_SIZE = 400  # Bounds SQL parameter lists, not the number of invoices returned.
Q = Decimal("0.001")
_PERIOD_KEYS = frozenset({"all", "day", "yesterday", "week", "month", "range"})


def resolve_settle_period(
    period: str | None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[datetime | None, datetime | None, str]:
    """حدود فلترة تاريخ الفاتورة. all = بدون حد (كل المفتوح).

    week = آخر 7 أيام تقويمية (وليس من الاثنين فقط) حتى لا تختفي وجبات نهاية الأسبوع.
    """
    from datetime import timedelta, timezone

    from app.datetime_local import (
        local_day_start_utc,
        local_period_bounds,
        now_local,
        parse_local_date_range,
    )

    key = (period or "all").strip().lower()
    if key not in _PERIOD_KEYS:
        key = "all"
    if key == "range":
        bounds = parse_local_date_range(date_from or "", date_to or "")
        if bounds is None:
            return None, None, "all"
        return bounds[0], bounds[1], "range"
    if key == "all":
        return None, None, "all"
    if key == "yesterday":
        today = now_local().date()
        start = local_day_start_utc(today - timedelta(days=1))
        end = local_day_start_utc(today)
        return start, end, "yesterday"
    if key == "week":
        # آخر 7 أيام تشمل أمس واليوم — أوضح للمحاسبة التشغيلية من أسبوع الاثنين–الأحد.
        today = now_local().date()
        end = local_day_start_utc(today + timedelta(days=1))
        start = local_day_start_utc(today - timedelta(days=6))
        return start, end, "week"
    start, end = local_period_bounds(key)
    return start, end, key


def settle_period_label_ar(
    period: str,
    *,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """نص عربي يوضح الفترة المطبّقة للمستخدم."""
    from app.datetime_local import format_local_dt, to_local

    names = {
        "all": "كل المفتوح (بدون حد تاريخ)",
        "day": "اليوم",
        "yesterday": "أمس",
        "week": "آخر 7 أيام",
        "month": "هذا الشهر",
        "range": "فترة محددة",
    }
    base = names.get(period, period)
    if period == "all" or created_from is None or created_to is None:
        return base
    if period == "range" and date_from and date_to:
        return f"{base}: من {date_from} إلى {date_to}"
    # نهاية حصرية — اعرض آخر يوم مشمول
    end_inclusive = to_local(created_to)
    if end_inclusive is not None and hasattr(end_inclusive, "date"):
        from datetime import timedelta

        end_day = (end_inclusive - timedelta(seconds=1)).strftime("%Y-%m-%d")
    else:
        end_day = format_local_dt(created_to, "%Y-%m-%d")
    start_day = format_local_dt(created_from, "%Y-%m-%d")
    return f"{base} ({start_day} ← {end_day})"


def settle_period_query(
    *,
    tab: str,
    period: str,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """سلسلة استعلام للحفاظ على الفلترة عند تبديل التبويب."""
    params: dict[str, str] = {"tab": tab or "guest"}
    if period and period != "all":
        params["period"] = period
    if period == "range":
        if date_from:
            params["from"] = date_from
        if date_to:
            params["to"] = date_to
    return urlencode(params)


def invoice_and_room_counts(by_room: dict[Any, list]) -> tuple[int, int]:
    """عدد الفواتير وعدد الشقق المعروضة كبطاقات."""
    invoice_count = sum(len(rows) for rows in by_room.values() if rows)
    room_count = sum(1 for rows in by_room.values() if rows)
    return int(invoice_count), int(room_count)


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


def _outstanding(row, paid: dict, returned: dict, loyalty: dict) -> Decimal:
    sid = row.sale_id
    remaining = _q(row.total) - returned.get(sid, Decimal("0"))
    if remaining < 0:
        remaining = Decimal("0")
    due = remaining - paid.get(sid, Decimal("0")) - loyalty.get(sid, Decimal("0"))
    if due < 0:
        return Decimal("0")
    return due.quantize(Q)


def _meal_flags(db: Session, sale_ids: list[int], breakfast_on: bool) -> dict[int, bool]:
    """Return meal sale IDs mapped to their breakfast flag; omit laundry-only sales."""
    from modules.catalog.models import Product, ProductCategory
    from modules.hotel.booking_models import HotelBookingService
    from modules.hotel.breakfast_settle import product_is_hotel_breakfast
    from modules.hotel.folio import is_laundry_service
    from modules.sales.models import SaleLine

    flags = dict.fromkeys(sale_ids, False)
    if not flags:
        return flags
    for sid, code, name in db.execute(
        select(HotelBookingService.sale_id, HotelBookingService.service_code, HotelBookingService.name_ar)
        .where(HotelBookingService.sale_id.in_(sale_ids))
    ):
        if (code or "").strip().upper() == "LAUNDRY" or is_laundry_service(name):
            flags.pop(sid, None)
    if flags:
        products_by_sale = defaultdict(list)
        for sid, product in db.execute(
            select(SaleLine.sale_id, Product)
            .outerjoin(Product, Product.id == SaleLine.product_id)
            .where(SaleLine.sale_id.in_(flags))
            .options(
                load_only(Product.name_ar, Product.is_hotel_breakfast),
                joinedload(Product.category).load_only(ProductCategory.name_ar),
            )
        ):
            products_by_sale[sid].append(product)
        for sid, products in products_by_sale.items():
            if all(p is not None and is_laundry_service(p.name_ar) for p in products):
                del flags[sid]
            elif breakfast_on:
                flags[sid] = all(product_is_hotel_breakfast(p) for p in products)
    return flags


def _open_meal_rows(
    db: Session,
    query,
    *,
    breakfast_on: bool = False,
    emit_mixed_breakfast: bool = False,
):
    """Page by the first selected column (unique ID); classify only unpaid invoices."""
    from modules.hotel.folio import is_laundry_service

    order_key = query.selected_columns[0]
    page = query.order_by(order_key.desc()).limit(_BATCH_SIZE)
    linked = "service_code" in query.selected_columns
    cursor = None
    while True:
        rows = db.execute(page if cursor is None else page.where(order_key < cursor)).all()
        if not rows:
            break
        cursor = rows[-1][0]
        candidates = [
            row for row in rows
            if (row.service_code or "").strip().upper() != "LAUNDRY"
            and not is_laundry_service(row.note)
        ] if linked else rows
        balances = _maps_for_sales(db, [row.sale_id for row in candidates])
        from modules.hotel.breakfast_settle import pending_mixed_breakfast_costs_many

        mixed_map = (
            pending_mixed_breakfast_costs_many(db, [row.sale_id for row in candidates])
            if emit_mixed_breakfast and breakfast_on
            else {}
        )
        open_rows = []
        for row in candidates:
            due = _outstanding(row, *balances)
            mixed_bf = mixed_map.get(int(row.sale_id), Decimal("0"))
            if due > 0 or mixed_bf > 0:
                open_rows.append((row, due, mixed_bf))
        flags = _meal_flags(db, [row.sale_id for row, _, _ in open_rows], breakfast_on)
        for row, due, mixed_bf in open_rows:
            if row.sale_id not in flags:
                continue
            if due > 0:
                yield row, due, flags[row.sale_id]
            if emit_mixed_breakfast and mixed_bf > 0:
                yield row, mixed_bf, True
        if len(rows) < _BATCH_SIZE:
            break


def load_settle_index(
    db: Session,
    *,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
):
    """يرجع (charges_by_room, guests_by_room, unlinked, unlinked_total) دون كتابة.

    created_from/created_to اختياريان لفلترة تاريخ فاتورة البيع (UTC).
    """
    from modules.hotel.breakfast_settle import hotel_breakfast_included_enabled
    from modules.hotel.models import RoomCharge
    from modules.hotel.service import SettleIndexCharge
    from modules.sales.models import Sale, SaleContext, SaleStatus

    breakfast_on = hotel_breakfast_included_enabled(db)
    charge_filters = [
        RoomCharge.is_settled.is_(False),
        Sale.status == SaleStatus.COMPLETED,
    ]
    if created_from is not None:
        charge_filters.append(Sale.created_at >= created_from)
    if created_to is not None:
        charge_filters.append(Sale.created_at < created_to)
    charges = (
        select(
            RoomCharge.id, RoomCharge.sale_id, RoomCharge.room_id, RoomCharge.booking_id,
            RoomCharge.guest_name_snapshot, RoomCharge.service_code, RoomCharge.note, Sale.total,
        )
        .join(Sale, Sale.id == RoomCharge.sale_id)
        .where(*charge_filters)
    )
    by_room: dict[int, list] = {}
    guests: dict[int, list[str]] = {}
    for rc, due, is_breakfast in _open_meal_rows(
        db, charges, breakfast_on=breakfast_on, emit_mixed_breakfast=True
    ):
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
                is_breakfast=is_breakfast,
            )
        )

    unlinked_filters = [
        Sale.status == SaleStatus.COMPLETED,
        Sale.context_type == SaleContext.ROOM,
        ~Sale.id.in_(select(RoomCharge.sale_id)),
    ]
    if created_from is not None:
        unlinked_filters.append(Sale.created_at >= created_from)
    if created_to is not None:
        unlinked_filters.append(Sale.created_at < created_to)
    unlinked_sales = select(Sale.id.label("sale_id"), Sale.created_at, Sale.total).where(
        *unlinked_filters
    )
    unlinked = [
        UnlinkedInvoice(sale_id=row.sale_id, created_at=row.created_at, outstanding=due)
        for row, due, _ in _open_meal_rows(db, unlinked_sales)
    ]
    unlinked_total = sum((row.outstanding for row in unlinked), Decimal(0))
    return by_room, guests, unlinked, unlinked_total.quantize(Q)


def settlement_total(charges_by_room, unlinked_total: Decimal) -> Decimal:
    return sum(
        (charge.outstanding for charges in charges_by_room.values() for charge in charges),
        unlinked_total,
    ).quantize(Q)


def load_room_settlement_total(db: Session) -> Decimal:
    by_room, _, _, unlinked_total = load_settle_index(db)
    return settlement_total(by_room, unlinked_total)


@dataclass(frozen=True)
class MealClaimSummary:
    """مستحقات وجبات الشقق + إفطار الفندق لمطالبة المطعم للفندق."""

    guest_total: Decimal
    breakfast_total: Decimal
    all_total: Decimal
    guest_count: int
    breakfast_count: int


def load_meal_claim_summary(db: Session) -> MealClaimSummary:
    """ملخص سريع لمطالبة محاسب المطعم بالفندق (بدون حجوزات/ذمم إقامة)."""
    from modules.hotel.breakfast_settle import split_charges_by_breakfast

    by_room, _, _, unlinked_total = load_settle_index(db)
    _bf_by_room, _guest_by_room, breakfast_total, guest_total = split_charges_by_breakfast(
        by_room
    )
    guest_count = sum(len(rows) for rows in _guest_by_room.values())
    breakfast_count = sum(len(rows) for rows in _bf_by_room.values())
    # فواتير غرف غير مربوطة تُحسب ضمن مطالبة المطعم مع وجبات النزيل
    guest_total = (guest_total + unlinked_total).quantize(Q)
    all_total = settlement_total(by_room, unlinked_total)
    return MealClaimSummary(
        guest_total=guest_total,
        breakfast_total=breakfast_total,
        all_total=all_total,
        guest_count=int(guest_count),
        breakfast_count=int(breakfast_count),
    )

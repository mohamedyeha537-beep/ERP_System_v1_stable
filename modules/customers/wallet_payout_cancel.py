"""إلغاء أدمن لصرف استرداد محفظة سُجّل بالخطأ."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from modules.customers.models import Customer, CustomerWalletTransaction, WalletTxnKind
from modules.customers.service import CustomersError, adjust_wallet, get_customer
from modules.hotel.shift_expenses import is_wallet_refund_expense
from modules.hotel.shift_models import HotelShift, HotelShiftStatus
from modules.payments.models import Purchase, PurchaseKind
from modules.payments.service import delete_purchase

_CUSTOMER_IN_NOTE = re.compile(r"عميل\s*#\s*(\d+)")
_MIN_REASON = 8
_PAYOUT_NOTE_PREFIX = "صرف استرداد محفظة"
_CANCEL_NOTE_PREFIX = "إلغاء صرف استرداد"


def _q(amount) -> Decimal:
    return Decimal(str(amount or 0)).quantize(Decimal("0.001"))


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_wallet_payout_customer_id(purchase: Purchase | None) -> int | None:
    if purchase is None:
        return None
    blob = f"{purchase.note or ''} {purchase.supplier or ''}"
    m = _CUSTOMER_IN_NOTE.search(blob)
    if m:
        return int(m.group(1))
    return None


def list_recent_wallet_payouts(db: Session, *, limit: int = 25) -> list[Purchase]:
    rows = list(
        db.scalars(
            select(Purchase)
            .options(joinedload(Purchase.method))
            .where(
                Purchase.kind == PurchaseKind.EXPENSE,
                Purchase.expense_category.like("استرداد محفظة%"),
            )
            .order_by(Purchase.id.desc())
            .limit(max(1, int(limit)))
        )
        .unique()
        .all()
    )
    return [p for p in rows if is_wallet_refund_expense(p)]


def _matching_payout_spend(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    around: datetime | None,
) -> CustomerWalletTransaction | None:
    rows = list(
        db.scalars(
            select(CustomerWalletTransaction)
            .where(
                CustomerWalletTransaction.customer_id == int(customer_id),
                CustomerWalletTransaction.kind == WalletTxnKind.SPEND,
            )
            .order_by(CustomerWalletTransaction.id.desc())
            .limit(80)
        ).all()
    )
    want = -_q(amount)
    candidates = [
        t
        for t in rows
        if _q(t.amount) == want
        and (t.note or "").strip().startswith(_PAYOUT_NOTE_PREFIX)
    ]
    if not candidates:
        return None
    pivot = _ensure_utc(around)
    if pivot is None:
        return candidates[0]

    def _delta(txn: CustomerWalletTransaction) -> float:
        ts = _ensure_utc(txn.created_at) or pivot
        return abs((ts - pivot).total_seconds())

    return min(candidates, key=_delta)


def cancel_wallet_payout(
    db: Session,
    *,
    purchase_id: int,
    reason: str,
    user_id: int | None = None,
) -> tuple[Customer, CustomerWalletTransaction]:
    """يعيد رصيد المحفظة ويعكس خروج النقد دون حذف سجل الصرف الأصلي."""
    why = (reason or "").strip()
    if len(why) < _MIN_REASON:
        raise CustomersError("اكتب سبب الإلغاء (8 أحرف على الأقل).")

    purchase = db.get(Purchase, int(purchase_id))
    if purchase is None:
        raise CustomersError("صرف الاسترداد غير موجود أو أُلغي مسبقاً.")
    if purchase.kind != PurchaseKind.EXPENSE or not is_wallet_refund_expense(purchase):
        raise CustomersError("هذه الحركة ليست صرف استرداد محفظة.")

    if purchase.hotel_shift_id:
        shift = db.get(HotelShift, int(purchase.hotel_shift_id))
        if shift is not None and shift.status == HotelShiftStatus.CLOSED:
            raise CustomersError(
                "الجلسة مقفلة. أعد الجلسة لمسودة أولاً ثم ألغِ صرف المحفظة."
            )

    customer_id = parse_wallet_payout_customer_id(purchase)
    if customer_id is None:
        raise CustomersError("تعذّر تحديد العميل من بيان صرف المحفظة.")
    customer = get_customer(db, int(customer_id))
    if customer is None:
        raise CustomersError("العميل غير موجود.")

    amount = _q(purchase.amount)
    if amount <= 0:
        raise CustomersError("مبلغ الصرف غير صالح.")

    spend = _matching_payout_spend(
        db,
        customer_id=int(customer.id),
        amount=amount,
        around=purchase.created_at,
    )
    if spend is None:
        raise CustomersError("لم تُوجد حركة خصم المحفظة المقابلة لهذا الصرف.")

    already = db.scalar(
        select(CustomerWalletTransaction.id).where(
            CustomerWalletTransaction.customer_id == int(customer.id),
            CustomerWalletTransaction.note.like(
                f"{_CANCEL_NOTE_PREFIX} — مصروف #{int(purchase.id)}%"
            ),
        )
    )
    if already is not None:
        raise CustomersError("صرف الاسترداد غير موجود أو أُلغي مسبقاً.")

    restore_note = f"{_CANCEL_NOTE_PREFIX} — مصروف #{int(purchase.id)} — {why}"[:250]
    adjust_wallet(
        db,
        customer_id=int(customer.id),
        amount=amount,
        note=restore_note,
        user_id=user_id,
    )
    txn = (
        db.query(CustomerWalletTransaction)
        .filter(CustomerWalletTransaction.customer_id == int(customer.id))
        .order_by(CustomerWalletTransaction.id.desc())
        .first()
    )
    if txn is None:
        raise CustomersError("تعذّر تسجيل عكس حركة المحفظة.")

    from modules.gl.reversal import reverse_by_idempotency_key

    reverse_by_idempotency_key(
        db,
        f"purchase:expense:{int(purchase.id)}",
        description_suffix=" — إلغاء صرف محفظة",
        created_by_id=user_id,
    )

    delete_purchase(db, int(purchase.id), reverse_stock=False, user_id=user_id)

    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:  # noqa: BLE001
        pass

    db.refresh(customer)
    return customer, txn

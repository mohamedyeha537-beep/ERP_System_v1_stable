# -*- coding: utf-8 -*-
"""طلبات استرداد محفظة محوّلة لأمين الخزينة (من الخزينة الرئيسية للفندق)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from modules.customers.models import (
    Customer,
    CustomerWalletTransaction,
    WalletRefundRequest,
    WalletRefundRequestStatus,
)
from modules.customers.service import CustomersError, get_customer
from modules.customers.wallet_credits import (
    _MIN_CREDIT,
    _customer_label,
    payout_customer_wallet_with_receipt,
)
from modules.payments.models import PaymentMethod
from modules.payments.service import (
    ensure_hotel_treasury_payment_methods,
    ensure_owner_equity_payment_methods,
    is_hotel_treasury_payment_method,
    is_owner_equity_payment_method,
    method_current_balance,
)


def _money(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.001"))


def request_remaining(row: WalletRefundRequest) -> Decimal:
    total = _money(row.amount)
    paid = _money(getattr(row, "amount_paid", 0))
    rem = total - paid
    return rem if rem > 0 else Decimal("0.000")


def pending_refund_total_for_customer(db: Session, customer_id: int) -> Decimal:
    rows = db.scalars(
        select(WalletRefundRequest).where(
            WalletRefundRequest.customer_id == int(customer_id),
            WalletRefundRequest.status == WalletRefundRequestStatus.PENDING,
        )
    ).all()
    total = Decimal("0")
    for r in rows:
        total += request_remaining(r)
    return total.quantize(Decimal("0.001"))


def available_wallet_for_payout(db: Session, customer: Customer) -> Decimal:
    bal = _money(customer.wallet_balance)
    pending = pending_refund_total_for_customer(db, int(customer.id))
    avail = bal - pending
    return avail if avail > 0 else Decimal("0.000")


def list_pending_wallet_refund_requests(
    db: Session, *, limit: int = 100
) -> list[WalletRefundRequest]:
    return list(
        db.scalars(
            select(WalletRefundRequest)
            .options(joinedload(WalletRefundRequest.customer))
            .where(WalletRefundRequest.status == WalletRefundRequestStatus.PENDING)
            .order_by(WalletRefundRequest.id.asc())
            .limit(limit)
        )
        .unique()
        .all()
    )


def count_pending_wallet_refund_requests(db: Session) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(WalletRefundRequest)
            .where(WalletRefundRequest.status == WalletRefundRequestStatus.PENDING)
        )
        or 0
    )


def sum_pending_wallet_refund_requests(db: Session) -> Decimal:
    total = Decimal("0")
    for r in list_pending_wallet_refund_requests(db, limit=500):
        total += request_remaining(r)
    return total.quantize(Decimal("0.001"))


def create_wallet_refund_request(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    note: str = "",
    user_id: int | None = None,
) -> WalletRefundRequest:
    c = get_customer(db, int(customer_id))
    if c is None or not c.is_active:
        raise CustomersError("العميل غير موجود أو غير نشط.")
    amt = _money(amount)
    if amt <= 0:
        raise CustomersError("مبلغ الاسترداد يجب أن يكون موجباً.")
    avail = available_wallet_for_payout(db, c)
    if amt > avail + Decimal("0.0005"):
        raise CustomersError(
            f"المبلغ أكبر من الرصيد المتاح للتحويل ({avail} د.ل). "
            "قد يكون هناك طلب معلّق مسبقاً لنفس العميل."
        )
    row = WalletRefundRequest(
        customer_id=int(c.id),
        amount=amt,
        amount_paid=Decimal("0.000"),
        note=(note or "").strip() or None,
        status=WalletRefundRequestStatus.PENDING,
        requested_by_id=user_id,
    )
    db.add(row)
    db.flush()
    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:  # noqa: BLE001
        pass
    return row


def cancel_wallet_refund_request(
    db: Session,
    *,
    request_id: int,
    user_id: int | None = None,
    note: str = "",
) -> WalletRefundRequest:
    row = db.get(WalletRefundRequest, int(request_id))
    if row is None:
        raise CustomersError("طلب الاسترداد غير موجود.")
    if row.status != WalletRefundRequestStatus.PENDING:
        raise CustomersError("لا يمكن إلغاء طلب غير معلّق.")
    if _money(getattr(row, "amount_paid", 0)) > Decimal("0.0005"):
        raise CustomersError(
            "تم صرف جزء من الطلب مسبقاً — لا يمكن إلغاؤه بالكامل. أكمل المتبقي أو راجع الإدارة."
        )
    row.status = WalletRefundRequestStatus.CANCELLED
    row.cancelled_by_id = user_id
    row.cancelled_at = datetime.now(timezone.utc)
    row.cancel_note = (note or "").strip() or None
    db.flush()
    return row


def list_hotel_treasury_payout_methods(db: Session) -> list[PaymentMethod]:
    """خزينة الفندق + حساب المالك (يُسمح للمالك بالسالب)."""
    wallets = ensure_hotel_treasury_payment_methods(db)
    owners = ensure_owner_equity_payment_methods(db)
    rows = [
        wallets["CASH"],
        wallets["BANK"],
        owners["CASH"],
        owners["BANK"],
    ]
    out: list[PaymentMethod] = []
    seen: set[int] = set()
    for m in rows:
        if m is None or not m.is_active or not m.can_pay:
            continue
        if int(m.id) in seen:
            continue
        seen.add(int(m.id))
        out.append(m)
    return out


def _allowed_refund_pay_method(pm: PaymentMethod | None) -> bool:
    if pm is None or not pm.is_active or not pm.can_pay:
        return False
    return is_hotel_treasury_payment_method(pm) or is_owner_equity_payment_method(pm)


def fulfill_wallet_refund_request(
    db: Session,
    *,
    request_id: int,
    payment_method_id: int | None = None,
    amount: Decimal | None = None,
    allocations: list[tuple[int, Decimal]] | None = None,
    user_id: int | None = None,
    note: str = "",
    proof_upload=None,
    bank_ref: str | None = None,
) -> tuple[WalletRefundRequest, Customer, CustomerWalletTransaction | None]:
    """صرف كامل أو جزئي؛ يمكن توزيع المبلغ على أكثر من خزينة (كاش + مصرف…).

    allocations: [(payment_method_id, amount), ...]
    أو payment_method_id + amount (دفعة واحدة).
    """
    row = db.get(WalletRefundRequest, int(request_id))
    if row is None:
        raise CustomersError("طلب الاسترداد غير موجود.")
    if row.status != WalletRefundRequestStatus.PENDING:
        raise CustomersError("هذا الطلب ليس معلّقاً.")

    remaining = request_remaining(row)
    if remaining <= 0:
        raise CustomersError("لا متبقي على هذا الطلب.")

    parts: list[tuple[int, Decimal]] = []
    if allocations:
        for pmid, amt in allocations:
            a = _money(amt)
            if a <= 0:
                continue
            parts.append((int(pmid), a))
    elif payment_method_id is not None:
        a = _money(amount if amount is not None else remaining)
        if a > 0:
            parts.append((int(payment_method_id), a))
    if not parts:
        raise CustomersError("أدخل مبلغاً للصرف من خزينة واحدة على الأقل.")

    pay_total = sum((a for _p, a in parts), Decimal("0")).quantize(Decimal("0.001"))
    if pay_total <= 0:
        raise CustomersError("أدخل مبلغاً موجباً.")
    if pay_total > remaining + Decimal("0.0005"):
        raise CustomersError(
            f"مجموع الدفعات ({pay_total} د.ل) أكبر من المتبقي على الطلب ({remaining} د.ل)."
        )

    # تحقق مسبق من الأرصدة (ما عدا المالك) قبل أي خصم
    for pmid, a in parts:
        pm = db.get(PaymentMethod, int(pmid))
        if not _allowed_refund_pay_method(pm):
            raise CustomersError(
                "اختر خزينة الفندق أو حساب المالك فقط لتنفيذ الطلب."
            )
        if not is_owner_equity_payment_method(pm):
            bal = method_current_balance(db, int(pm.id))
            if a > bal + Decimal("0.0005"):
                raise CustomersError(
                    f"رصيد «{pm.name_ar}» ({bal} د.ل) لا يكفي للمبلغ ({a} د.ل)."
                )

    extra = (note or "").strip()
    base_note = (row.note or "").strip()
    combined = " — ".join(x for x in (base_note, extra, "تنفيذ أمين الخزينة") if x)

    last_txn: CustomerWalletTransaction | None = None
    last_purchase_id: int | None = None
    last_pm_id: int | None = None
    customer = get_customer(db, int(row.customer_id))
    if customer is None:
        raise CustomersError("العميل غير موجود.")

    for pmid, a in parts:
        pm = db.get(PaymentMethod, int(pmid))
        assert pm is not None
        # إيصال مصرفي فقط على أول دفعة بنكية في هذه العملية
        use_proof = None
        use_ref = None
        from modules.payments.service import (
            payment_method_kind_matches,
            payment_method_requires_operation_ref,
        )
        from modules.payments.models import PaymentMethodKind

        is_bank = payment_method_kind_matches(pm, PaymentMethodKind.BANK) or (
            payment_method_requires_operation_ref(pm)
        )
        if is_bank:
            use_proof = proof_upload
            use_ref = bank_ref

        customer, last_txn, purchase = payout_customer_wallet_with_receipt(
            db,
            customer_id=int(row.customer_id),
            amount=a,
            payment_method_id=int(pm.id),
            user_id=user_id,
            note=combined[:500],
            proof_upload=use_proof,
            bank_ref=use_ref,
            allow_hotel_treasury=True,
            skip_pending_reserve_check=True,
        )
        last_purchase_id = int(purchase.id)
        last_pm_id = int(pm.id)

    row.amount_paid = (_money(getattr(row, "amount_paid", 0)) + pay_total).quantize(
        Decimal("0.001")
    )
    row.payment_method_id = last_pm_id
    row.purchase_id = last_purchase_id
    if request_remaining(row) <= Decimal("0.0005"):
        row.status = WalletRefundRequestStatus.FULFILLED
        row.fulfilled_by_id = user_id
        row.fulfilled_at = datetime.now(timezone.utc)
        row.amount_paid = _money(row.amount)
    db.flush()
    return row, customer, last_txn


def parse_fulfill_allocations_from_form(form) -> list[tuple[int, Decimal]]:
    """من حقول النموذج pay_amount_<id>=..."""
    parts: list[tuple[int, Decimal]] = []
    for key in form.keys():
        if not str(key).startswith("pay_amount_"):
            continue
        raw_id = str(key)[len("pay_amount_") :]
        if not raw_id.isdigit():
            continue
        raw_amt = str(form.get(key) or "0").strip().replace(",", ".")
        if not raw_amt:
            continue
        try:
            amt = Decimal(raw_amt).quantize(Decimal("0.001"))
        except (InvalidOperation, ValueError):
            raise CustomersError(f"مبلغ غير صالح للمحفظة #{raw_id}.") from None
        if amt > 0:
            parts.append((int(raw_id), amt))
    return parts


def pending_request_rows_for_display(db: Session) -> list[dict]:
    """صفوف لصفحة أمين الخزينة."""
    out: list[dict] = []
    for r in list_pending_wallet_refund_requests(db):
        c = r.customer
        rem = request_remaining(r)
        paid = _money(getattr(r, "amount_paid", 0))
        out.append(
            {
                "id": int(r.id),
                "customer_id": int(r.customer_id),
                "label": _customer_label(c) if c else f"عميل #{r.customer_id}",
                "phone": (c.phone or "").strip() if c else "",
                "amount": _money(r.amount),
                "amount_paid": paid,
                "remaining": rem,
                "note": r.note or "",
                "created_at": r.created_at,
                "wallet_balance": (
                    _money(c.wallet_balance) if c else Decimal("0")
                ),
            }
        )
    return out

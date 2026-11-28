"""تحويل رصيد محفظة عميل/شركة إلى حساب الاستقبال أو الخزينة الرئيسية (حالات خاصة).

للأدمن افتراضياً (صلاحية customers:wallet_to_cash)؛ يمكن منحها لأمين الخزينة.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.customers.models import Customer, CustomerWalletTransaction
from modules.customers.service import CustomersError, adjust_wallet, get_customer
from modules.payments.models import PaymentMethod, PaymentMethodKind, PaymentTransfer
from modules.payments.service import (
    PaymentsError,
    ensure_hotel_reception_payment_methods,
    record_owner_capital,
)
from modules.payments.shift_handoff_service import ensure_main_treasury_payment_methods


DEST_RECEPTION = "reception"
DEST_MAIN_TREASURY = "main_treasury"
_MIN = Decimal("0.001")


def _label(c: Customer) -> str:
    from modules.customers.models import CustomerType

    if c.customer_type == CustomerType.COMPANY:
        return (c.company_name or c.name or "").strip() or f"شركة #{c.id}"
    return (c.name or "").strip() or f"عميل #{c.id}"


def resolve_wallet_to_cash_destination(
    db: Session,
    *,
    destination: str,
    method_kind: str = "CASH",
) -> PaymentMethod:
    """يعيد حساب الاستقبال أو الخزينة الرئيسية (كاش/مصرف)."""
    dest = (destination or "").strip().lower()
    kind_raw = (method_kind or "CASH").strip().upper()
    key = "BANK" if kind_raw == "BANK" else "CASH"

    if dest == DEST_RECEPTION:
        methods = ensure_hotel_reception_payment_methods(db)
        pm = methods.get(key)
    elif dest == DEST_MAIN_TREASURY:
        methods = ensure_main_treasury_payment_methods(db)
        pm = methods.get(key)
    else:
        raise CustomersError(
            "اختر الوجهة: استقبال الفندق أو الخزينة الرئيسية."
        )
    if pm is None or not pm.is_active:
        raise CustomersError("حساب الوجهة غير متاح.")
    return pm


def transfer_wallet_to_cash_account(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    destination: str,
    method_kind: str = "CASH",
    user_id: int | None = None,
    note: str = "",
) -> tuple[Customer, CustomerWalletTransaction, PaymentTransfer]:
    """ينقص محفظة العميل ويزيد رصيد حساب الاستقبال أو الخزينة الرئيسية.

    للحالات الخاصة فقط (تصحيح/إقفال رصيد لصالح التشغيل).
    ليس صرفاً نقدياً للنزيل — لذلك يزيد الحساب النقدي ولا ينقصه.
    """
    c = get_customer(db, int(customer_id))
    if c is None or not c.is_active:
        raise CustomersError("العميل غير موجود أو غير نشط.")

    bal = Decimal(str(c.wallet_balance or 0)).quantize(Decimal("0.001"))
    amt = Decimal(str(amount)).quantize(Decimal("0.001"))
    if amt < _MIN:
        raise CustomersError("المبلغ يجب أن يكون أكبر من صفر.")
    if amt > bal + Decimal("0.0005"):
        raise CustomersError(f"المبلغ أكبر من رصيد المحفظة ({bal} د.ل).")

    pm = resolve_wallet_to_cash_destination(
        db, destination=destination, method_kind=method_kind
    )
    label = _label(c)
    stmt = (note or "").strip()
    transfer_note = f"تحويل محفظة عميل #{c.id} — {label} → {pm.name_ar}"
    if stmt:
        transfer_note = f"{transfer_note} — {stmt}"[:500]

    try:
        transfer = record_owner_capital(
            db,
            to_payment_method_id=int(pm.id),
            amount=amt,
            user_id=user_id,
            note=transfer_note,
        )
    except PaymentsError as exc:
        raise CustomersError(str(exc)) from exc

    wallet_note = f"تحويل إلى {pm.name_ar} (حالة خاصة)"
    if stmt:
        wallet_note = f"{wallet_note} — {stmt}"[:250]

    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=-amt,
        note=wallet_note,
        user_id=user_id,
    )
    txn = db.scalar(
        select(CustomerWalletTransaction)
        .where(CustomerWalletTransaction.customer_id == int(c.id))
        .order_by(CustomerWalletTransaction.id.desc())
        .limit(1)
    )
    if txn is None:
        raise CustomersError("تعذّر تسجيل حركة المحفظة.")

    try:
        from modules.hotel.audit import log_audit

        log_audit(
            db,
            entity_type="customer",
            entity_id=int(c.id),
            action="wallet_to_cash",
            field_name="wallet_balance",
            old_value=str(bal),
            new_value=str((bal - amt).quantize(Decimal("0.001"))),
            reason=transfer_note,
            user_id=user_id,
        )
    except Exception:  # noqa: BLE001
        pass

    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:  # noqa: BLE001
        pass

    db.refresh(c)
    return c, txn, transfer

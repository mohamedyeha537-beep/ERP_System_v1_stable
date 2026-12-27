"""شحن محفظة العميل/الشركة بإيصال قبض (كاش أو مصرف) دون حجز."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from modules.customers.models import (
    Customer,
    CustomerBusinessDomain,
    CustomerType,
    CustomerWalletTransaction,
)
from modules.customers.service import (
    CustomersError,
    adjust_wallet,
    create_customer,
    ensure_company_customer,
    get_customer,
    get_or_create_by_phone,
    require_valid_phone,
)
from modules.payments.models import PaymentMethodKind, PaymentTransfer
from modules.payments.service import (
    PaymentsError,
    assert_hotel_payment_method,
    payment_method_kind_matches,
    payment_method_requires_operation_ref,
    record_owner_capital,
)


_STATIC_ROOT = Path(__file__).resolve().parents[2] / "app" / "static"


def _customer_label(c: Customer) -> str:
    if c.customer_type == CustomerType.COMPANY:
        return (c.company_name or c.name or "").strip() or f"شركة #{c.id}"
    return (c.name or "").strip() or f"عميل #{c.id}"


def topup_customer_wallet_with_receipt(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    payment_method_id: int,
    user_id: int | None = None,
    note: str = "",
    proof_upload: StarletteUploadFile | None = None,
    bank_ref: str | None = None,
) -> tuple[Customer, CustomerWalletTransaction, PaymentTransfer]:
    """يقبض المبلغ في خزينة الاستقبال ويشحن محفظة العميل."""
    from modules.hotel.uploads import save_hotel_payment_proof

    c = get_customer(db, int(customer_id))
    if c is None or not c.is_active:
        raise CustomersError("العميل غير موجود أو غير نشط.")
    amt = Decimal(str(amount)).quantize(Decimal("0.001"))
    if amt <= 0:
        raise CustomersError("مبلغ الشحن يجب أن يكون موجباً.")

    try:
        pm = assert_hotel_payment_method(
            db, int(payment_method_id), user=None, allow_restaurant=False
        )
    except Exception as exc:  # noqa: BLE001
        raise CustomersError(str(exc)) from exc

    needs_ref = payment_method_requires_operation_ref(pm)
    is_bank = payment_method_kind_matches(pm, PaymentMethodKind.BANK) or needs_ref
    proof_fn: str | None = None
    ref = (bank_ref or "").strip()
    if is_bank:
        if proof_upload is None or not (getattr(proof_upload, "filename", None) or "").strip():
            raise CustomersError("أرفق صورة إيصال التحويل المصرفي.")
        if not ref:
            raise CustomersError(
                "أدخل رقم العملية التي أُجريت في حساب توا أو المصرف قبل تسجيل التحويل."
            )
        try:
            proof_fn = save_hotel_payment_proof(proof_upload, _STATIC_ROOT)
        except ValueError as exc:
            raise CustomersError(str(exc)) from exc

    label = _customer_label(c)
    stmt = (note or "").strip()
    transfer_note = f"شحن محفظة عميل #{c.id} — {label}"
    if stmt:
        transfer_note = f"{transfer_note} — {stmt}"[:500]

    try:
        tf = record_owner_capital(
            db,
            to_payment_method_id=int(pm.id),
            amount=amt,
            user_id=user_id,
            note=transfer_note,
            bank_ref=ref or None,
        )
    except PaymentsError as exc:
        raise CustomersError(str(exc)) from exc

    wallet_note = f"إيصال شحن محفظة — {pm.name_ar}"
    if stmt:
        wallet_note = f"{wallet_note} — {stmt}"[:250]

    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=amt,
        note=wallet_note,
        user_id=user_id,
    )
    txn = (
        db.query(CustomerWalletTransaction)
        .filter(CustomerWalletTransaction.customer_id == int(c.id))
        .order_by(CustomerWalletTransaction.id.desc())
        .first()
    )
    if txn is None:
        raise CustomersError("تعذّر تسجيل حركة المحفظة.")
    txn.payment_method_id = int(pm.id)
    txn.proof_filename = proof_fn
    txn.transfer_id = int(tf.id)
    db.flush()

    try:
        from modules.hotel.booking_service import apply_wallet_to_cover_booking_dues

        apply_wallet_to_cover_booking_dues(
            db, customer_id=int(c.id), user_id=user_id
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).exception(
            "wallet top-up auto-settle failed customer_id=%s", c.id
        )

    db.refresh(c)
    return c, txn, tf


def resolve_or_create_wallet_customer(
    db: Session,
    *,
    customer_id: int | None = None,
    phone: str = "",
    name: str = "",
    customer_type: str = "INDIVIDUAL",
    company_name: str = "",
) -> Customer:
    """يفتح حساب فرد/شركة إن لزم لشحن المحفظة بدون حجز."""
    if customer_id:
        c = get_customer(db, int(customer_id))
        if c is None or not c.is_active:
            raise CustomersError("العميل المختار غير صالح.")
        return c

    ctype = (customer_type or "INDIVIDUAL").strip().upper()
    if ctype == "COMPANY":
        cname = (company_name or name or "").strip()
        if not cname:
            raise CustomersError("اسم الشركة مطلوب.")
        phone_raw = (phone or "").strip()
        if not phone_raw:
            raise CustomersError("هاتف الشركة مطلوب لفتح الحساب.")
        return ensure_company_customer(
            db,
            company_name=cname,
            phone=require_valid_phone(phone_raw),
        )

    phone_n = require_valid_phone(phone)
    display = (name or "").strip()
    if not display:
        raise CustomersError("اسم العميل مطلوب.")
    return get_or_create_by_phone(
        db,
        phone=phone_n,
        name=display,
        business_domain=CustomerBusinessDomain.HOTEL,
    )

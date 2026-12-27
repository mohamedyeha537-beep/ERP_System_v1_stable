"""تفويض خصم مبلغ ثابت على فاتورة المطعم: OTP واتساب أو كود مشرف."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from modules.hr.models import Employee
from modules.sales.void_service import VoidError, authenticate_void_supervisor


class InvoiceDiscountAuthError(ValueError):
    pass


def _normalize_amount(raw) -> str:
    try:
        amount = Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvoiceDiscountAuthError("أدخل مبلغ خصم صالحاً أكبر من صفر.") from exc
    if amount <= 0:
        raise InvoiceDiscountAuthError("أدخل مبلغ خصم صالحاً أكبر من صفر.")
    return str(amount.quantize(Decimal("0.001")))


def authorize_invoice_money_discount(
    db: Session,
    *,
    sale_id: int,
    discount_amount,
    supervisor_pin: str = "",
    discount_otp: str = "",
    session: dict | None = None,
) -> Employee | None:
    """يكفي كود المشرف أو رمز واتساب المطابق لمبلغ الخصم والفاتورة."""
    pin = "".join(ch for ch in str(supervisor_pin or "") if ch.isdigit())
    otp = "".join(ch for ch in str(discount_otp or "") if ch.isdigit())
    amount_key = _normalize_amount(discount_amount)

    pin_error: str | None = None
    if pin:
        try:
            return authenticate_void_supervisor(db, pin)
        except VoidError as exc:
            pin_error = str(exc)
            if not otp:
                raise InvoiceDiscountAuthError(pin_error) from exc

    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_DISCOUNT,
        SupervisorOtpError,
        otp_purpose_required,
        peek_pos_discount_pending,
        verify_refund_otp,
    )

    if not otp_purpose_required(db, PURPOSE_POS_DISCOUNT):
        raise InvoiceDiscountAuthError(
            pin_error
            or "أدخل كود المشرف (4 أرقام). اعتماد واتساب معطّل من الإعدادات."
        )
    if not otp:
        raise InvoiceDiscountAuthError(
            "اطلب رمز واتساب للمشرف أو أدخل كود المشرف قبل تطبيق الخصم."
        )
    if session is None:
        raise InvoiceDiscountAuthError("اطلب رمز موافقة المشرف أولاً ثم أدخله.")
    pending = peek_pos_discount_pending(session)
    if pending is None:
        raise InvoiceDiscountAuthError(
            "اطلب رمز موافقة المشرف أولاً (زر «إرسال رمز للمشرف») ثم أدخله."
        )
    if int(pending.get("sale_id") or 0) != int(sale_id):
        raise InvoiceDiscountAuthError("رمز الموافقة لفاتورة أخرى — اطلب رمزاً جديداً.")
    if str(pending.get("discount_amount") or "") != amount_key:
        raise InvoiceDiscountAuthError(
            "رمز الموافقة لمبلغ خصم مختلف — اطلب رمزاً جديداً لهذا المبلغ."
        )
    try:
        verify_refund_otp(
            db,
            purpose=PURPOSE_POS_DISCOUNT,
            domain=BusinessDomain.RESTAURANT,
            ref_type="sale",
            ref_id=int(sale_id),
            code=otp,
            consume=False,
        )
    except SupervisorOtpError as exc:
        raise InvoiceDiscountAuthError(str(exc)) from exc
    return None


def consume_invoice_money_discount_otp(
    db: Session,
    *,
    sale_id: int,
    discount_otp: str,
    session: dict | None,
) -> None:
    """يستهلك الرمز بعد نجاح تطبيق الخصم حتى لا يُحرق قبل اكتمال العملية."""
    otp = (discount_otp or "").strip()
    if not otp:
        return
    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_DISCOUNT,
        SupervisorOtpError,
        clear_pos_discount_pending,
        verify_refund_otp,
    )

    try:
        verify_refund_otp(
            db,
            purpose=PURPOSE_POS_DISCOUNT,
            domain=BusinessDomain.RESTAURANT,
            ref_type="sale",
            ref_id=int(sale_id),
            code=otp,
            consume=True,
        )
    except SupervisorOtpError as exc:
        raise InvoiceDiscountAuthError(str(exc)) from exc
    if session is not None:
        clear_pos_discount_pending(session)

"""تصحيح أدمن لتحويل خزينة يدوي نُفّذ من الحساب الخطأ."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.payments.models import PaymentTransfer, PaymentTransferType
from modules.payments.service import (
    TRANSFER_STATUS_DRAFT,
    TRANSFER_STATUS_POSTED,
    TRANSFER_STATUS_VOIDED,
    PaymentsError,
    method_current_balance,
    record_manual_transfer,
)

CORRECTABLE_TRANSFER_TYPES = frozenset({PaymentTransferType.MANUAL})
_OPENING_FLOAT_MARKERS = ("فكة افتتاح",)


class TransferCorrectionError(Exception):
    pass


def transfer_status(tf: PaymentTransfer) -> str:
    return (getattr(tf, "status", None) or TRANSFER_STATUS_POSTED).strip().upper()


def transfer_is_correctable(tf: PaymentTransfer | None) -> bool:
    if tf is None:
        return False
    if tf.transfer_type not in CORRECTABLE_TRANSFER_TYPES:
        return False
    note = (tf.note or "").strip()
    return not any(marker in note for marker in _OPENING_FLOAT_MARKERS)


def _replacement_is_live(status: str | None) -> bool:
    st = (status or TRANSFER_STATUS_POSTED).strip().upper()
    return st in ("", TRANSFER_STATUS_POSTED, TRANSFER_STATUS_DRAFT)


def live_replacement_for(db: Session, transfer_id: int) -> PaymentTransfer | None:
    rows = list(
        db.scalars(
            select(PaymentTransfer)
            .where(PaymentTransfer.replaces_transfer_id == int(transfer_id))
            .order_by(PaymentTransfer.id.desc())
        ).all()
    )
    for row in rows:
        if _replacement_is_live(getattr(row, "status", None)):
            return row
    return None


def posted_replacement_for(db: Session, transfer_id: int) -> PaymentTransfer | None:
    row = live_replacement_for(db, transfer_id)
    if row is None:
        return None
    st = transfer_status(row)
    if st in ("", TRANSFER_STATUS_POSTED):
        return row
    return None


def _lock_transfer(db: Session, transfer_id: int) -> PaymentTransfer | None:
    return db.scalar(
        select(PaymentTransfer)
        .where(PaymentTransfer.id == int(transfer_id))
        .with_for_update()
    )


def _assert_not_linked_advance(db: Session, transfer_id: int) -> None:
    from modules.payments.purchase_advance_models import PurchaseAdvance

    linked = db.scalar(
        select(PurchaseAdvance.id).where(
            (PurchaseAdvance.transfer_id == int(transfer_id))
            | (PurchaseAdvance.return_transfer_id == int(transfer_id))
        )
    )
    if linked is not None:
        raise TransferCorrectionError(
            "هذا التحويل مربوط بعهدة مشتريات شخصية. صحّحه من مسار العهدة وليس من عكس التحويل العام."
        )


def reverse_posted_manual_transfer(
    db: Session,
    *,
    transfer_id: int,
    user_id: int | None,
    reason: str | None = None,
) -> PaymentTransfer:
    tf = _lock_transfer(db, int(transfer_id))
    if tf is None:
        raise TransferCorrectionError("التحويل غير موجود.")
    if not transfer_is_correctable(tf):
        raise TransferCorrectionError(
            "يمكن تصحيح التحويلات اليدوية فقط. تحويلات اعتماد الجلسة وفكة الافتتاح والمرتجعات لا تُعكس من هنا."
        )
    _assert_not_linked_advance(db, int(tf.id))
    live = live_replacement_for(db, int(tf.id))
    if live is not None:
        raise TransferCorrectionError(
            f"يوجد تصحيح قائم بالتحويل #{int(live.id)}. أكمل ذلك التصحيح أو ألغه أولاً."
        )
    st = transfer_status(tf)
    if st == TRANSFER_STATUS_VOIDED:
        return tf
    if st == TRANSFER_STATUS_DRAFT:
        raise TransferCorrectionError("التحويل مسودة ولم يُرحَّل بعد.")
    if st != TRANSFER_STATUS_POSTED:
        raise TransferCorrectionError("يمكن عكس التحويل المنشور فقط.")

    amount = Decimal(str(tf.amount or 0)).quantize(Decimal("0.001"))
    dest_bal = method_current_balance(db, int(tf.to_payment_method_id))
    if dest_bal + Decimal("0.0005") < amount:
        raise TransferCorrectionError(
            "لا يمكن عكس التحويل لأن رصيد الحساب المستلم أقل من المبلغ. أعد الرصيد أولاً ثم أعد المحاولة."
        )

    from modules.gl.operational_reversal import (
        FinancialReversalError,
        reverse_financial_by_source,
    )

    why = (reason or "").strip() or "تصحيح تحويل خزينة"
    try:
        reverse_financial_by_source(
            db,
            source_type="payment_transfer",
            source_id=int(tf.id),
            user_id=user_id,
            reason=why,
        )
    except FinancialReversalError as exc:
        raise TransferCorrectionError(str(exc)) from exc
    db.flush()
    refreshed = db.get(PaymentTransfer, int(transfer_id))
    if refreshed is None or transfer_status(refreshed) != TRANSFER_STATUS_VOIDED:
        raise TransferCorrectionError("تعذّر عكس التحويل.")
    return refreshed


def execute_corrected_manual_transfer(
    db: Session,
    *,
    replaces_transfer_id: int,
    from_payment_method_id: int,
    to_payment_method_id: int,
    amount: Decimal,
    user_id: int | None,
    note: str | None = None,
    bank_ref: str | None = None,
) -> PaymentTransfer:
    original = _lock_transfer(db, int(replaces_transfer_id))
    if original is None:
        raise TransferCorrectionError("التحويل الأصلي غير موجود.")
    if not transfer_is_correctable(original):
        raise TransferCorrectionError("لا يمكن تنفيذ تصحيح لهذا النوع من التحويل.")
    if transfer_status(original) != TRANSFER_STATUS_VOIDED:
        raise TransferCorrectionError("اعكس العملية الخاطئة أولاً ثم نفّذ العملية الصحيحة.")
    existing = live_replacement_for(db, int(original.id))
    if existing is not None:
        raise TransferCorrectionError(
            f"نُفّذت عملية تصحيح مسبقاً بالتحويل #{int(existing.id)}."
        )
    try:
        corrected = record_manual_transfer(
            db,
            from_payment_method_id=int(from_payment_method_id),
            to_payment_method_id=int(to_payment_method_id),
            amount=Decimal(str(amount)),
            user_id=user_id,
            note=note,
            bank_ref=bank_ref,
        )
    except PaymentsError as exc:
        raise TransferCorrectionError(str(exc)) from exc
    corrected.replaces_transfer_id = int(original.id)
    db.flush()
    return corrected


def extract_bank_ref_from_note(note: str | None) -> str:
    text = (note or "").strip()
    marker = "رقم العملية:"
    if marker not in text:
        return ""
    rest = text.split(marker, 1)[1].strip()
    if "—" in rest:
        rest = rest.split("—", 1)[0].strip()
    return rest.split()[0] if rest else ""

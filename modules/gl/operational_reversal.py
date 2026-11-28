"""عكس العمليات المالية التشغيلية مع قيد GL عكسي.

الأدمن يملك الصلاحية افتراضياً (gl:reverse_entry).
يمكن منحها لأمين الخزينة من إدارة الأدوار عند الحاجة.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from modules.gl.models import GlJournalEntry, GlJournalEntryStatus
from modules.gl.reversal import reverse_by_idempotency_key

logger = logging.getLogger(__name__)


class FinancialReversalError(Exception):
    pass


@dataclass(frozen=True)
class FinancialReversalResult:
    entry_id: int
    reverse_entry_id: int | None
    source_type: str
    source_id: int | None
    category_ar: str
    operational_ar: str
    gl_only: bool


# تصنيف عربي لأنواع المصدر الشائعة
_SOURCE_CATEGORY: dict[str, str] = {
    "hotel_booking_payment": "قبض",
    "sale_payment": "قبض",
    "purchase_payment": "صرف",
    "purchase_expense": "صرف",
    "purchase_asset": "صرف",
    "purchase_inventory": "صرف",
    "salary_advance": "صرف",
    "payroll_payment": "صرف",
    "payment_transfer": "تحويل",
    "hotel_booking_payment_refund": "استرداد",
    "sale_return": "استرداد",
    "refund_payment": "استرداد",
    "manual": "قيد يدوي",
}


def category_ar_for_source(source_type: str | None) -> str:
    st = (source_type or "").strip()
    if st.endswith("_reverse"):
        return "عكس سابق"
    return _SOURCE_CATEGORY.get(st, "قيد محاسبي")


def _original_idempotency_key(entry: GlJournalEntry) -> str | None:
    key = (entry.idempotency_key or "").strip()
    if not key:
        return None
    if key.startswith("reverse:"):
        return None
    if ":superseded:" in key:
        return key.split(":superseded:", 1)[0]
    return key


def reverse_financial_journal_entry(
    db: Session,
    entry_id: int,
    *,
    user_id: int | None = None,
    reason: str | None = None,
) -> FinancialReversalResult:
    """يعكس قيد يومية + الأثر التشغيلي المعروف (قبض/صرف/تحويل/استرداد)."""
    entry = db.get(GlJournalEntry, int(entry_id))
    if entry is None:
        raise FinancialReversalError("القيد غير موجود.")
    if entry.status == GlJournalEntryStatus.REVERSED:
        raise FinancialReversalError("هذا القيد معكوس مسبقاً.")
    if entry.status != GlJournalEntryStatus.POSTED:
        raise FinancialReversalError("يمكن عكس القيود المرحّلة فقط.")

    source_type = (entry.source_type or "").strip()
    if source_type.endswith("_reverse"):
        raise FinancialReversalError("لا يمكن عكس قيد العكس نفسه.")

    orig_key = _original_idempotency_key(entry)
    if not orig_key:
        raise FinancialReversalError("لا يوجد مفتاح قيد يمكن عكسه.")

    why = (reason or "").strip() or "عكس قيد مالي"
    category = category_ar_for_source(source_type)
    source_id = int(entry.source_id) if entry.source_id is not None else None

    # أنواع لها معالج تشغيلي كامل (يشمل عكس GL داخلياً أو نكمله بعده)
    if source_type == "hotel_booking_payment_refund" and source_id is not None:
        from modules.hotel.booking_service import (
            BookingError,
            revert_hotel_booking_payment_refund,
        )

        try:
            revert_hotel_booking_payment_refund(
                db, source_id, user_id=user_id, reason=why
            )
        except BookingError as exc:
            raise FinancialReversalError(str(exc)) from exc
        rev = db.get(GlJournalEntry, entry_id)
        rev_id = None
        if rev is not None and rev.status == GlJournalEntryStatus.REVERSED:
            # القيد الأصلي صار REVERSED؛ ابحث عن العكس
            from sqlalchemy import select

            rev_id = db.scalar(
                select(GlJournalEntry.id).where(
                    GlJournalEntry.reversed_entry_id == int(entry_id)
                )
            )
            if rev_id is None:
                rev_id = db.scalar(
                    select(GlJournalEntry.id).where(
                        GlJournalEntry.idempotency_key == f"reverse:{orig_key}"
                    )
                )
        return FinancialReversalResult(
            entry_id=int(entry_id),
            reverse_entry_id=int(rev_id) if rev_id else None,
            source_type=source_type,
            source_id=source_id,
            category_ar=category,
            operational_ar="أُلغي الاسترداد واستُعيد رصيد الحجز",
            gl_only=False,
        )

    if source_type == "hotel_booking_payment" and source_id is not None:
        from modules.hotel.booking_service import (
            BookingError,
            reverse_hotel_booking_payment,
        )

        try:
            reverse_hotel_booking_payment(
                db, source_id, user_id=user_id, reason=why
            )
        except BookingError as exc:
            raise FinancialReversalError(str(exc)) from exc
        from sqlalchemy import select

        rev_id = db.scalar(
            select(GlJournalEntry.id).where(
                GlJournalEntry.reversed_entry_id == int(entry_id)
            )
        )
        if rev_id is None:
            rev_id = db.scalar(
                select(GlJournalEntry.id).where(
                    GlJournalEntry.idempotency_key == f"reverse:{orig_key}"
                )
            )
        return FinancialReversalResult(
            entry_id=int(entry_id),
            reverse_entry_id=int(rev_id) if rev_id else None,
            source_type=source_type,
            source_id=source_id,
            category_ar=category,
            operational_ar="أُلغي القبض وخُصم من مدفوع الحجز",
            gl_only=False,
        )

    if source_type == "payment_transfer" and source_id is not None:
        op_msg = _void_payment_transfer(db, source_id, user_id=user_id, reason=why)
        rev = reverse_by_idempotency_key(
            db,
            orig_key,
            description_suffix=f" — {why}",
            created_by_id=user_id,
            ignore_cutover=True,
        )
        return FinancialReversalResult(
            entry_id=int(entry_id),
            reverse_entry_id=int(rev.id) if rev else None,
            source_type=source_type,
            source_id=source_id,
            category_ar=category,
            operational_ar=op_msg,
            gl_only=False,
        )

    # باقي الأنواع: عكس محاسبي فقط مع رسالة واضحة
    rev = reverse_by_idempotency_key(
        db,
        orig_key,
        description_suffix=f" — {why}",
        created_by_id=user_id,
        ignore_cutover=True,
    )
    if rev is None:
        raise FinancialReversalError(
            "تعذّر إنشاء قيد العكس — قد يكون القيد معكوساً أو غير مرحّل."
        )

    return FinancialReversalResult(
        entry_id=int(entry_id),
        reverse_entry_id=int(rev.id),
        source_type=source_type or "unknown",
        source_id=source_id,
        category_ar=category,
        operational_ar=(
            "عُكس القيد المحاسبي فقط — راجع الحركة التشغيلية المرتبطة يدوياً إن لزم"
        ),
        gl_only=True,
    )


def reverse_financial_by_source(
    db: Session,
    *,
    source_type: str,
    source_id: int,
    user_id: int | None = None,
    reason: str | None = None,
) -> FinancialReversalResult:
    """عكس عبر نوع المصدر ومعرّفه (من شاشات القبض/الصرف/التحويل/الاسترداد)."""
    from sqlalchemy import select

    st = (source_type or "").strip()
    sid = int(source_id)
    why = (reason or "").strip() or "عكس قيد مالي"
    key = f"{st}:{sid}"
    entry = db.scalar(
        select(GlJournalEntry).where(
            GlJournalEntry.idempotency_key == key,
            GlJournalEntry.status == GlJournalEntryStatus.POSTED,
        )
    )
    if entry is None:
        entry = db.scalar(
            select(GlJournalEntry)
            .where(
                GlJournalEntry.source_type == st,
                GlJournalEntry.source_id == sid,
                GlJournalEntry.status == GlJournalEntryStatus.POSTED,
            )
            .order_by(GlJournalEntry.id.desc())
        )
    if entry is not None:
        return reverse_financial_journal_entry(
            db, int(entry.id), user_id=user_id, reason=reason
        )

    # بدون قيد GL (وضع ظل معطّل): نفّذ العكس التشغيلي مباشرةً للأنواع المدعومة
    category = category_ar_for_source(st)
    if st == "hotel_booking_payment_refund":
        from modules.hotel.booking_service import (
            BookingError,
            revert_hotel_booking_payment_refund,
        )

        try:
            revert_hotel_booking_payment_refund(
                db, sid, user_id=user_id, reason=why
            )
        except BookingError as exc:
            raise FinancialReversalError(str(exc)) from exc
        return FinancialReversalResult(
            entry_id=0,
            reverse_entry_id=None,
            source_type=st,
            source_id=sid,
            category_ar=category,
            operational_ar="أُلغي الاسترداد واستُعيد رصيد الحجز (بدون قيد GL)",
            gl_only=False,
        )
    if st == "hotel_booking_payment":
        from modules.hotel.booking_service import (
            BookingError,
            reverse_hotel_booking_payment,
        )

        try:
            reverse_hotel_booking_payment(db, sid, user_id=user_id, reason=why)
        except BookingError as exc:
            raise FinancialReversalError(str(exc)) from exc
        return FinancialReversalResult(
            entry_id=0,
            reverse_entry_id=None,
            source_type=st,
            source_id=sid,
            category_ar=category,
            operational_ar="أُلغي القبض وخُصم من مدفوع الحجز (بدون قيد GL)",
            gl_only=False,
        )
    if st == "payment_transfer":
        op_msg = _void_payment_transfer(db, sid, user_id=user_id, reason=why)
        return FinancialReversalResult(
            entry_id=0,
            reverse_entry_id=None,
            source_type=st,
            source_id=sid,
            category_ar=category,
            operational_ar=f"{op_msg} (بدون قيد GL)",
            gl_only=False,
        )

    raise FinancialReversalError(f"لا يوجد قيد مرحّل للمصدر {st} #{sid}.")


def _void_payment_transfer(
    db: Session,
    transfer_id: int,
    *,
    user_id: int | None,
    reason: str,
) -> str:
    from modules.payments.models import PaymentTransfer
    from modules.payments.service import (
        TRANSFER_STATUS_DRAFT,
        TRANSFER_STATUS_POSTED,
        TRANSFER_STATUS_VOIDED,
    )

    tf = db.get(PaymentTransfer, int(transfer_id))
    if tf is None:
        raise FinancialReversalError("التحويل غير موجود.")
    st = (getattr(tf, "status", None) or TRANSFER_STATUS_POSTED).strip().upper()
    if st == TRANSFER_STATUS_VOIDED:
        return "التحويل ملغى مسبقاً — عُكس القيد المحاسبي إن وُجد"
    if st == TRANSFER_STATUS_DRAFT:
        raise FinancialReversalError("التحويل مسودة ولم يُرحَّل بعد.")
    tf.status = TRANSFER_STATUS_VOIDED
    if hasattr(tf, "voided_at"):
        tf.voided_at = datetime.now(timezone.utc)
    if hasattr(tf, "voided_by_id") and user_id:
        tf.voided_by_id = int(user_id)
    note = (getattr(tf, "note", None) or "").strip()
    tag = f"[عكس: {reason}]"
    if tag not in note:
        tf.note = f"{note} {tag}".strip() if note else tag
    db.flush()
    return "أُلغي التحويل (VOIDED) وعُكس أثره على الأرصدة عبر قيد العكس"

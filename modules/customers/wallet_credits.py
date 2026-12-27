"""أرصدة محفظة قابلة للصرف (استرداد) — شارة + قائمة + صرف بإيصال."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from modules.customers.models import Customer, CustomerWalletTransaction
from modules.customers.service import CustomersError, adjust_wallet, get_customer
from modules.payments.models import PaymentMethodDomain, PaymentMethodKind, Purchase
from modules.payments.service import (
    PaymentsError,
    assert_hotel_payment_method,
    payment_method_kind_matches,
    payment_method_requires_operation_ref,
    record_expense,
)


_STATIC_ROOT = Path(__file__).resolve().parents[2] / "app" / "static"
_MIN_CREDIT = Decimal("0.001")


def _customer_label(c: Customer) -> str:
    from modules.customers.models import CustomerType

    if c.customer_type == CustomerType.COMPANY:
        return (c.company_name or c.name or "").strip() or f"شركة #{c.id}"
    return (c.name or "").strip() or f"عميل #{c.id}"


def _classify_credit_note(note: str) -> str:
    n = (note or "").strip()
    if any(k in n for k in ("فائض", "ترحيل فائض", "رصيد حجز", "تصحيح فائض")):
        return "overpay"
    if any(k in n for k in ("إيصال شحن", "شحن محفظة", "شحن")):
        return "topup"
    if "عمولة" in n:
        return "commission"
    if "إلغاء خصم" in n:
        return "reversal"
    if n.startswith("تعديل"):
        return "adjust"
    return "other"


def _origin_copy(kinds: set[str]) -> tuple[str, str]:
    """(origin_kind, Arabic explanation)."""
    kinds = {k for k in kinds if k not in ("reversal", "adjust")}
    if not kinds:
        return "unknown", "لا توجد حركات إضافة مسجّلة — راجع بطاقة العميل."
    has_topup = "topup" in kinds
    has_overpay = "overpay" in kinds
    if has_topup and has_overpay:
        return (
            "mixed",
            "مزيج: شحن مسبق + فائض حجوزات. الشحن يُخصم من الحجوزات القادمة؛ "
            "الفائض مال دفعه النزيل زيادة عن الفاتورة.",
        )
    if has_topup:
        return (
            "topup",
            "شحن محفظة مسبقاً. هذا مال قبضته الاستقبال/المصرف مسبقاً ويُخصم تلقائياً "
            "من الحجوزات — لا تُقفله إلا إن تأكدت أنه ليس مستحقاً للعميل.",
        )
    if has_overpay:
        return (
            "overpay",
            "فائض دفع على حجز: النزيل دفع أكثر من المطلوب عند المغادرة أو أثناء الإقامة، "
            "فنُقل الفرق إلى المحفظة بدل صرفه نقداً فوراً. ليس ديناً على الخزينة حتى يُصرف.",
        )
    if kinds == {"commission"}:
        return "commission", "عمولة شركة سياحة مستحقة للوكالة حتى التسوية."
    if kinds <= {"reversal", "other", "adjust"}:
        return (
            "other",
            "رصيد ناتج عن تعديل أو عكس خصم تلقائي. راجع حركات الإضافة أدناه قبل أي إجراء.",
        )
    return "other", "راجع حركات الإضافة أدناه لمعرفة مصدر الرصيد."


def _wallet_source_hints(
    db: Session, customer: Customer
) -> tuple[str, list[str], str, str, list[dict]]:
    """ملاحظة آخر إضافة + نزلاء مرتبطون + تصنيف المصدر + آخر إضافات."""
    from modules.hotel.booking_models import HotelBooking

    last_note = ""
    credit_events: list[dict] = []
    origin_kinds: set[str] = set()
    source_txs = db.scalars(
        select(CustomerWalletTransaction)
        .where(
            CustomerWalletTransaction.customer_id == int(customer.id),
            CustomerWalletTransaction.amount > 0,
            or_(
                CustomerWalletTransaction.note.like("%شحن%"),
                CustomerWalletTransaction.note.like("%إيصال%"),
                CustomerWalletTransaction.note.like("%فائض%"),
                CustomerWalletTransaction.note.like("%عمولة%"),
                CustomerWalletTransaction.note.like("%رصيد حجز%"),
            ),
        )
        .order_by(CustomerWalletTransaction.id.desc())
        .limit(20)
    ).all()
    recent = db.scalars(
        select(CustomerWalletTransaction)
        .where(
            CustomerWalletTransaction.customer_id == int(customer.id),
            CustomerWalletTransaction.amount > 0,
        )
        .order_by(CustomerWalletTransaction.id.desc())
        .limit(8)
    ).all()
    for tx in source_txs or recent:
        amt = Decimal(str(tx.amount or 0))
        note = (tx.note or "").strip()
        if amt <= 0:
            continue
        origin_kinds.add(_classify_credit_note(note))
        if not last_note and note:
            last_note = note
        if len(credit_events) < 4:
            credit_events.append(
                {
                    "amount": amt.quantize(Decimal("0.001")),
                    "note": note or "—",
                    "at": tx.created_at,
                }
            )
    if not last_note:
        for tx in recent:
            note = (tx.note or "").strip()
            if note:
                last_note = note
                break

    origin_kind, origin_label = _origin_copy(origin_kinds)

    guest_names: list[str] = []
    seen: set[str] = set()
    bookings = db.scalars(
        select(HotelBooking)
        .where(
            (HotelBooking.customer_id == int(customer.id))
            | (HotelBooking.company_customer_id == int(customer.id))
        )
        .order_by(HotelBooking.id.desc())
        .limit(12)
    ).all()
    for b in bookings:
        nm = (getattr(b, "guest_name", None) or "").strip()
        ref = (getattr(b, "reference", None) or "").strip()
        if not nm:
            continue
        key = nm.casefold()
        if key in seen:
            continue
        seen.add(key)
        guest_names.append(f"{nm}" + (f" ({ref})" if ref else ""))
        if len(guest_names) >= 4:
            break
    return last_note, guest_names, origin_kind, origin_label, credit_events


def list_wallet_credit_customers(db: Session) -> list[Customer]:
    """عملاء نشطون لديهم رصيد محفظة موجب (قابل للاسترداد نقداً)."""
    rows = db.scalars(
        select(Customer)
        .where(
            Customer.is_active.is_(True),
            Customer.wallet_balance > _MIN_CREDIT,
        )
        .order_by(Customer.wallet_balance.desc(), Customer.id.desc())
    ).all()
    return list(rows)


def refundable_wallet_amount(db: Session, customer: Customer) -> Decimal:
    """ما يُصرف نقداً: رصيد المحفظة بعد حجز ما يغطي إقامة مفتوحة.

    النزيل المقيم لا يُصرف له حتى المغادرة. من عليه مستحق على حجز مفتوح
    تُحجز محفظته لذلك المستحق ولا تظهر كرصيد صرف.
    """
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.folio import build_guest_account

    bal = Decimal(str(customer.wallet_balance or 0)).quantize(Decimal("0.001"))
    if bal <= _MIN_CREDIT:
        return Decimal("0.000")
    cid = int(customer.id)
    bookings = list(
        db.scalars(
            select(HotelBooking).where(
                or_(
                    HotelBooking.customer_id == cid,
                    HotelBooking.company_customer_id == cid,
                ),
                HotelBooking.booking_status.notin_(
                    (
                        BookingStatus.CANCELLED,
                        BookingStatus.NO_SHOW,
                        BookingStatus.LATE_CANCELLATION,
                    )
                ),
            )
        ).all()
    )
    if any(b.booking_status == BookingStatus.CHECKED_IN for b in bookings):
        return Decimal("0.000")
    owed = Decimal("0")
    for booking in bookings:
        if booking.booking_status not in (
            BookingStatus.PENDING,
            BookingStatus.CONFIRMED,
            BookingStatus.CHECKED_IN,
        ):
            continue
        if getattr(booking, "record_kind", None) is not None:
            kind = getattr(booking.record_kind, "value", str(booking.record_kind))
            if kind == "QUOTATION":
                continue
        try:
            owed += Decimal(str(build_guest_account(db, int(booking.id)).amount_due or 0))
        except Exception:  # noqa: BLE001
            continue
    left = (bal - owed).quantize(Decimal("0.001"))
    return left if left > _MIN_CREDIT else Decimal("0.000")


def wallet_credits_summary(db: Session) -> tuple[list[dict], Decimal, int]:
    """صفوف العرض + إجمالي الأرصدة + العدد."""
    from modules.customers.wallet_refund_requests import (
        available_wallet_for_payout,
        pending_refund_total_for_customer,
    )

    rows: list[dict] = []
    total = Decimal("0")
    for c in list_wallet_credit_customers(db):
        bal = refundable_wallet_amount(db, c)
        if bal <= _MIN_CREDIT:
            continue
        total += bal
        from modules.customers.models import CustomerType

        last_note, guest_names, origin_kind, origin_label, credit_events = (
            _wallet_source_hints(db, c)
        )
        pending = pending_refund_total_for_customer(db, int(c.id))
        available = min(available_wallet_for_payout(db, c), bal)
        rows.append(
            {
                "customer": c,
                "id": int(c.id),
                "label": _customer_label(c),
                "phone": (c.phone or "").strip(),
                "balance": bal,
                "pending_treasury": pending,
                "available": available,
                "awaiting_treasury": pending > _MIN_CREDIT,
                "is_company": c.customer_type == CustomerType.COMPANY,
                "last_credit_note": last_note,
                "related_guests": guest_names,
                "origin_kind": origin_kind,
                "origin_label": origin_label,
                "credit_events": credit_events,
            }
        )
    return rows, total.quantize(Decimal("0.001")), len(rows)


def wallet_credits_nav_badge_count(db: Session) -> int:
    """عدد العملاء الذين يُصرف لهم فعلاً، بعد استبعاد المقيم ومن عليه مستحق."""
    from modules.hotel.booking_debts import bookings_list_pay_summaries
    from modules.hotel.booking_models import BookingStatus, HotelBooking, RecordKind

    customers = list_wallet_credit_customers(db)
    if not customers:
        return 0
    cids = [int(c.id) for c in customers]
    bookings = list(
        db.scalars(
            select(HotelBooking).where(
                or_(
                    HotelBooking.customer_id.in_(cids),
                    HotelBooking.company_customer_id.in_(cids),
                ),
                HotelBooking.booking_status.notin_(
                    (
                        BookingStatus.CANCELLED,
                        BookingStatus.NO_SHOW,
                        BookingStatus.LATE_CANCELLATION,
                    )
                ),
            )
        ).all()
    )
    by_customer: dict[int, list] = {cid: [] for cid in cids}
    due_ids: list[int] = []
    for booking in bookings:
        for cid in (
            getattr(booking, "customer_id", None),
            getattr(booking, "company_customer_id", None),
        ):
            if cid is None:
                continue
            icid = int(cid)
            if icid in by_customer:
                by_customer[icid].append(booking)
        if booking.booking_status in (
            BookingStatus.PENDING,
            BookingStatus.CONFIRMED,
            BookingStatus.CHECKED_IN,
        ):
            kind = getattr(booking, "record_kind", None)
            kind_val = getattr(kind, "value", str(kind) if kind is not None else "")
            if kind_val != RecordKind.QUOTATION.value and kind != RecordKind.QUOTATION:
                due_ids.append(int(booking.id))
    summaries = bookings_list_pay_summaries(db, due_ids) if due_ids else {}
    n = 0
    for customer in customers:
        cid = int(customer.id)
        rows = by_customer.get(cid) or []
        if any(b.booking_status == BookingStatus.CHECKED_IN for b in rows):
            continue
        bal = Decimal(str(customer.wallet_balance or 0)).quantize(Decimal("0.001"))
        owed = Decimal("0")
        for booking in rows:
            if booking.booking_status not in (
                BookingStatus.PENDING,
                BookingStatus.CONFIRMED,
                BookingStatus.CHECKED_IN,
            ):
                continue
            kind = getattr(booking, "record_kind", None)
            kind_val = getattr(kind, "value", str(kind) if kind is not None else "")
            if kind_val == "QUOTATION":
                continue
            owed += Decimal(str((summaries.get(int(booking.id)) or {}).get("due") or 0))
        left = (bal - owed).quantize(Decimal("0.001"))
        if left > _MIN_CREDIT:
            n += 1
    return n


def payout_customer_wallet_with_receipt(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    payment_method_id: int,
    user_id: int | None = None,
    note: str = "",
    proof_upload: StarletteUploadFile | None = None,
    bank_ref: str | None = None,
    allow_hotel_treasury: bool = False,
    skip_pending_reserve_check: bool = False,
) -> tuple[Customer, CustomerWalletTransaction, Purchase]:
    """صرف استرداد من محفظة العميل عبر كاش/مصرف الاستقبال (مصروف تشغيلي + خصم محفظة).

    allow_hotel_treasury=True: الصرف من خزينة الفندق (أمين الخزينة) دون ربط بجلسة الاستقبال.
    """
    from modules.hotel.uploads import save_hotel_payment_proof
    from modules.payments.models import PaymentMethodDomain
    from modules.payments.service import is_hotel_treasury_payment_method

    c = get_customer(db, int(customer_id))
    if c is None or not c.is_active:
        raise CustomersError("العميل غير موجود أو غير نشط.")
    bal = Decimal(str(c.wallet_balance or 0)).quantize(Decimal("0.001"))
    amt = Decimal(str(amount)).quantize(Decimal("0.001"))
    if amt <= 0:
        raise CustomersError("مبلغ الاسترداد يجب أن يكون موجباً.")
    if amt > bal + Decimal("0.0005"):
        raise CustomersError(
            f"المبلغ أكبر من رصيد المحفظة ({bal} د.ل)."
        )
    refundable = refundable_wallet_amount(db, c)
    if amt > refundable + Decimal("0.0005"):
        raise CustomersError(
            "لا يُصرف هذا الرصيد: النزيل ما زال مقيماً أو المحفظة تغطي مستحقاً على حجز مفتوح."
        )
    if not skip_pending_reserve_check and not allow_hotel_treasury:
        from modules.customers.wallet_refund_requests import available_wallet_for_payout

        avail = available_wallet_for_payout(db, c)
        if amt > avail + Decimal("0.0005"):
            raise CustomersError(
                f"المبلغ أكبر من المتاح بعد طلبات الخزينة المعلّقة ({avail} د.ل)."
            )

    if allow_hotel_treasury:
        from modules.payments.models import PaymentMethod
        from modules.payments.service import (
            ensure_hotel_treasury_payment_methods,
            ensure_owner_equity_payment_methods,
            is_owner_equity_payment_method,
        )

        ensure_hotel_treasury_payment_methods(db)
        ensure_owner_equity_payment_methods(db)
        pm = db.get(PaymentMethod, int(payment_method_id))
        ok = pm is not None and pm.is_active and (
            is_hotel_treasury_payment_method(pm) or is_owner_equity_payment_method(pm)
        )
        if not ok:
            raise CustomersError("اختر خزينة الفندق أو حساب المالك.")
    else:
        try:
            pm = assert_hotel_payment_method(
                db, int(payment_method_id), user=None, allow_restaurant=False
            )
        except Exception as exc:  # noqa: BLE001
            raise CustomersError(str(exc)) from exc
    if not getattr(pm, "can_pay", True):
        raise CustomersError(f"الحساب «{pm.name_ar}» غير مسموح بالصرف.")

    needs_ref = payment_method_requires_operation_ref(pm)
    is_bank = payment_method_kind_matches(pm, PaymentMethodKind.BANK) or needs_ref
    proof_fn: str | None = None
    ref = (bank_ref or "").strip()
    if is_bank:
        if proof_upload is None or not (getattr(proof_upload, "filename", None) or "").strip():
            raise CustomersError("أرفق صورة إيصال التحويل المصرفي لصرف الاسترداد.")
        if not ref:
            raise CustomersError(
                "أدخل رقم العملية المصرفية قبل تسجيل صرف الاسترداد."
            )
        try:
            proof_fn = save_hotel_payment_proof(proof_upload, _STATIC_ROOT)
        except ValueError as exc:
            raise CustomersError(str(exc)) from exc

    label = _customer_label(c)
    stmt = (note or "").strip()
    expense_note = f"استرداد محفظة عميل #{c.id} — {label}"
    if stmt:
        expense_note = f"{expense_note} — {stmt}"[:500]

    hotel_shift_id: int | None = None
    if not allow_hotel_treasury:
        try:
            from modules.hotel.shift_service import get_open_shift

            open_s = get_open_shift(db)
            if open_s is not None:
                hotel_shift_id = int(open_s.id)
        except Exception:  # noqa: BLE001
            hotel_shift_id = None

    try:
        purchase = record_expense(
            db,
            payment_method_id=int(pm.id),
            amount=amt,
            expense_category="استرداد محفظة عميل",
            supplier=label,
            note=expense_note,
            user_id=user_id,
            supplier_invoice_ref=ref or None,
            invoice_image_filename=proof_fn,
            business_domain=PaymentMethodDomain.HOTEL,
            hotel_shift_id=hotel_shift_id,
            allow_any_pay_wallet=True,
        )
    except PaymentsError as exc:
        raise CustomersError(str(exc)) from exc

    if hotel_shift_id and not getattr(purchase, "hotel_shift_id", None):
        purchase.hotel_shift_id = hotel_shift_id
        db.flush()

    wallet_note = f"صرف استرداد محفظة — {pm.name_ar}"
    if stmt:
        wallet_note = f"{wallet_note} — {stmt}"[:250]

    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=-amt,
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

    try:
        from modules.hotel.nav_badges import invalidate_hotel_nav_badges

        invalidate_hotel_nav_badges()
    except Exception:  # noqa: BLE001
        pass

    db.refresh(c)
    return c, txn, purchase


def write_off_wallet_credit(
    db: Session,
    *,
    customer_id: int,
    amount: Decimal,
    reason: str,
    user_id: int | None = None,
) -> tuple[Customer, CustomerWalletTransaction]:
    """يصفّر/ينقص رصيد المحفظة دون قبض أو صرف نقدي (بدون أثر على الخزينة)."""
    c = get_customer(db, int(customer_id))
    if c is None or not c.is_active:
        raise CustomersError("العميل غير موجود أو غير نشط.")
    why = (reason or "").strip()
    if len(why) < 8:
        raise CustomersError("اكتب سبب الإقفال (8 أحرف على الأقل).")

    from modules.customers.wallet_refund_requests import available_wallet_for_payout

    avail = available_wallet_for_payout(db, c)
    amt = Decimal(str(amount)).quantize(Decimal("0.001"))
    if amt <= 0:
        raise CustomersError("مبلغ الإقفال يجب أن يكون موجباً.")
    if amt > avail + Decimal("0.0005"):
        raise CustomersError(
            f"المبلغ أكبر من المتاح للإقفال ({avail} د.ل). "
            "إن وُجد طلب خزينة معلّق أكمله أو ألغه أولاً."
        )

    bal = Decimal(str(c.wallet_balance or 0)).quantize(Decimal("0.001"))
    wallet_note = f"تعديل — إقفال رصيد بدون حركة خزينة — {why}"[:250]
    adjust_wallet(
        db,
        customer_id=int(c.id),
        amount=-amt,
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

    try:
        from modules.hotel.audit import log_audit

        log_audit(
            db,
            entity_type="customer",
            entity_id=int(c.id),
            action="wallet_write_off",
            field_name="wallet_balance",
            old_value=str(bal),
            new_value=str((bal - amt).quantize(Decimal("0.001"))),
            reason=wallet_note,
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
    return c, txn

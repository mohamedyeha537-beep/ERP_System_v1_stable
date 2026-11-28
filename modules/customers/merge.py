"""دمج عملاء مكررين وتوحيد حجوزات الشركة تحت اسم واحد."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from modules.customers.models import (
    Customer,
    CustomerType,
    CustomerWalletTransaction,
    LoyaltyTransaction,
    ReferralEvent,
    WalletRefundRequest,
)
from modules.customers.service import CustomersError, merge_customer_domain


KeepNameFrom = Literal["survivor", "loser"]


@dataclass(frozen=True)
class MergeCustomersResult:
    survivor_id: int
    loser_id: int
    kept_name: str
    bookings_moved: int
    sales_moved: int
    wallet_added: Decimal
    points_added: Decimal


@dataclass(frozen=True)
class AttachCompanyBookingsResult:
    company_id: int
    company_name: str
    bookings_updated: int


def customer_display_name(customer: Customer) -> str:
    company = (customer.company_name or "").strip()
    name = (customer.name or "").strip()
    if customer.customer_type == CustomerType.COMPANY:
        return company or name or f"شركة #{customer.id}"
    return name or company or f"عميل #{customer.id}"


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


def _apply_kept_name(survivor: Customer, loser: Customer, keep_name_from: KeepNameFrom) -> str:
    source = survivor if keep_name_from == "survivor" else loser
    company = (source.company_name or "").strip() or None
    name = (source.name or "").strip() or None
    if survivor.customer_type == CustomerType.COMPANY or loser.customer_type == CustomerType.COMPANY:
        survivor.customer_type = CustomerType.COMPANY
        survivor.company_name = company or name
        if name and not (survivor.name or "").strip():
            survivor.name = name
    else:
        survivor.name = name or company
        if company:
            survivor.company_name = company
    return customer_display_name(survivor)


def merge_customers(
    db: Session,
    *,
    survivor_id: int,
    loser_id: int,
    keep_name_from: KeepNameFrom = "survivor",
) -> MergeCustomersResult:
    """ينقل حجوزات/مبيعات/محافظ العميل المكرر إلى الباقي ويؤرشف المكرر."""
    if int(survivor_id) == int(loser_id):
        raise CustomersError("اختر عميلين مختلفين للدمج.")
    if keep_name_from not in ("survivor", "loser"):
        raise CustomersError("اختر الاسم الذي تريد الإبقاء عليه.")

    survivor = db.execute(
        select(Customer).where(Customer.id == int(survivor_id)).with_for_update()
    ).scalar_one_or_none()
    loser = db.execute(
        select(Customer).where(Customer.id == int(loser_id)).with_for_update()
    ).scalar_one_or_none()
    if survivor is None or loser is None:
        raise CustomersError("أحد العميلَين غير موجود.")

    kept_name = _apply_kept_name(survivor, loser, keep_name_from)
    survivor.business_domain = merge_customer_domain(
        survivor.business_domain, loser.business_domain
    )
    if loser.customer_type == CustomerType.COMPANY:
        survivor.customer_type = CustomerType.COMPANY
        if not survivor.allow_company_credit and loser.allow_company_credit:
            survivor.allow_company_credit = True
        survivor.company_credit_limit = max(
            _money(survivor.company_credit_limit), _money(loser.company_credit_limit)
        )
        survivor.company_discount_percent = max(
            _money(survivor.company_discount_percent),
            _money(loser.company_discount_percent),
        )

    wallet_added = _money(loser.wallet_balance)
    points_added = _money(loser.points_balance)
    survivor.wallet_balance = _money(survivor.wallet_balance) + wallet_added
    survivor.points_balance = _money(survivor.points_balance) + points_added
    survivor.total_spent = _money(survivor.total_spent) + _money(loser.total_spent)
    survivor.visits_count = int(survivor.visits_count or 0) + int(loser.visits_count or 0)
    if loser.last_visit_at and (
        survivor.last_visit_at is None or loser.last_visit_at > survivor.last_visit_at
    ):
        survivor.last_visit_at = loser.last_visit_at

    bookings_moved = _reassign_hotel_bookings(
        db, survivor=survivor, loser=loser, kept_name=kept_name
    )
    sales_moved = _reassign_sales(db, survivor_id=survivor.id, loser_id=loser.id)
    _reassign_customer_children(db, survivor_id=survivor.id, loser_id=loser.id)
    _reassign_loyalty_and_wallet(db, survivor_id=survivor.id, loser_id=loser.id)
    _reassign_company_agreements(db, survivor_id=survivor.id, loser_id=loser.id)
    _reassign_messaging(db, survivor_id=survivor.id, loser_id=loser.id)

    loser.wallet_balance = Decimal("0.000")
    loser.points_balance = Decimal("0.000")
    loser.is_active = False
    note = (loser.notes or "").strip()
    merge_note = f"دُمج في العميل #{survivor.id} — الاسم الباقي: {kept_name}"
    loser.notes = f"{note}\n{merge_note}".strip() if note else merge_note
    # تحرير رقم الهاتف للبحث المستقبلي دون كسر القيد الفريد
    old_phone = (loser.phone or "").strip()
    tagged = f"merged-{loser.id}-{old_phone}"[:40]
    if tagged and tagged != survivor.phone:
        loser.phone = tagged
    db.flush()
    return MergeCustomersResult(
        survivor_id=int(survivor.id),
        loser_id=int(loser.id),
        kept_name=kept_name,
        bookings_moved=bookings_moved,
        sales_moved=sales_moved,
        wallet_added=wallet_added,
        points_added=points_added,
    )


def attach_orphan_bookings_to_company(
    db: Session, *, company_id: int
) -> AttachCompanyBookingsResult:
    """يلحق حجوزات نفس العميل المسجّلة كضيف فقط بحساب الشركة."""
    from modules.hotel.booking_models import GuestType, HotelBooking

    company = db.get(Customer, int(company_id))
    if company is None:
        raise CustomersError("الشركة غير موجودة.")
    if company.customer_type != CustomerType.COMPANY:
        raise CustomersError("هذا الخيار للشركات فقط.")
    company_name = customer_display_name(company)
    rows = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.company_customer_id.is_(None),
                HotelBooking.customer_id == int(company.id),
            )
        ).all()
    )
    for booking in rows:
        booking.company_customer_id = int(company.id)
        booking.company_name = company_name
        booking.guest_type = GuestType.COMPANY
        if not (booking.booking_payer or "").strip():
            booking.booking_payer = "COMPANY"
        if not (booking.stay_payer or "").strip():
            booking.stay_payer = "COMPANY"
    db.flush()
    return AttachCompanyBookingsResult(
        company_id=int(company.id),
        company_name=company_name,
        bookings_updated=len(rows),
    )


def _reassign_hotel_bookings(
    db: Session, *, survivor: Customer, loser: Customer, kept_name: str
) -> int:
    from modules.hotel.booking_models import GuestType, HotelBooking

    moved = 0
    guest_rows = list(
        db.scalars(
            select(HotelBooking).where(HotelBooking.customer_id == int(loser.id))
        ).all()
    )
    for booking in guest_rows:
        booking.customer_id = int(survivor.id)
        moved += 1
    company_rows = list(
        db.scalars(
            select(HotelBooking).where(
                HotelBooking.company_customer_id == int(loser.id)
            )
        ).all()
    )
    for booking in company_rows:
        booking.company_customer_id = int(survivor.id)
        if survivor.customer_type == CustomerType.COMPANY:
            booking.company_name = kept_name
            booking.guest_type = GuestType.COMPANY
        moved += 1
    # حجوزات كانت على العميل الباقي كضيف فقط وأصبحت شركة بعد الدمج
    if survivor.customer_type == CustomerType.COMPANY:
        orphan = list(
            db.scalars(
                select(HotelBooking).where(
                    HotelBooking.customer_id == int(survivor.id),
                    HotelBooking.company_customer_id.is_(None),
                )
            ).all()
        )
        for booking in orphan:
            booking.company_customer_id = int(survivor.id)
            booking.company_name = kept_name
            booking.guest_type = GuestType.COMPANY
            moved += 1
    db.flush()
    return moved


def _reassign_sales(db: Session, *, survivor_id: int, loser_id: int) -> int:
    from modules.sales.models import Sale

    r1 = db.execute(
        update(Sale)
        .where(Sale.customer_id == int(loser_id))
        .values(customer_id=int(survivor_id))
    )
    r2 = db.execute(
        update(Sale)
        .where(Sale.referrer_customer_id == int(loser_id))
        .values(referrer_customer_id=int(survivor_id))
    )
    return int(r1.rowcount or 0) + int(r2.rowcount or 0)


def _reassign_customer_children(db: Session, *, survivor_id: int, loser_id: int) -> None:
    db.execute(
        update(Customer)
        .where(Customer.parent_company_id == int(loser_id))
        .values(parent_company_id=int(survivor_id))
    )
    db.execute(
        update(ReferralEvent)
        .where(ReferralEvent.referrer_customer_id == int(loser_id))
        .values(referrer_customer_id=int(survivor_id))
    )
    db.execute(
        update(ReferralEvent)
        .where(ReferralEvent.buyer_customer_id == int(loser_id))
        .values(buyer_customer_id=int(survivor_id))
    )


def _reassign_loyalty_and_wallet(db: Session, *, survivor_id: int, loser_id: int) -> None:
    db.execute(
        update(LoyaltyTransaction)
        .where(LoyaltyTransaction.customer_id == int(loser_id))
        .values(customer_id=int(survivor_id))
    )
    db.execute(
        update(CustomerWalletTransaction)
        .where(CustomerWalletTransaction.customer_id == int(loser_id))
        .values(customer_id=int(survivor_id))
    )
    db.execute(
        update(WalletRefundRequest)
        .where(WalletRefundRequest.customer_id == int(loser_id))
        .values(customer_id=int(survivor_id))
    )


def _reassign_company_agreements(db: Session, *, survivor_id: int, loser_id: int) -> None:
    try:
        from modules.hotel.company_agreement_models import (
            CompanyAgreement,
            CompanyAgreementChangeRequest,
        )
    except Exception:  # noqa: BLE001
        return
    loser_agreement = db.scalar(
        select(CompanyAgreement).where(
            CompanyAgreement.company_customer_id == int(loser_id)
        )
    )
    survivor_agreement = db.scalar(
        select(CompanyAgreement).where(
            CompanyAgreement.company_customer_id == int(survivor_id)
        )
    )
    db.execute(
        update(CompanyAgreementChangeRequest)
        .where(CompanyAgreementChangeRequest.company_customer_id == int(loser_id))
        .values(company_customer_id=int(survivor_id))
    )
    if loser_agreement is None:
        return
    if survivor_agreement is None:
        loser_agreement.company_customer_id = int(survivor_id)
        db.flush()
        return
    # الإبقاء على عقد الباقي وحذف عقد المكرر بعد نقل الطلبات
    db.delete(loser_agreement)
    db.flush()


def _reassign_messaging(db: Session, *, survivor_id: int, loser_id: int) -> None:
    try:
        from modules.messaging.models import (
            CustomerMessagingProfile,
            MessageConversation,
            MessageOutbox,
        )
    except Exception:  # noqa: BLE001
        return
    survivor_profile = db.scalar(
        select(CustomerMessagingProfile).where(
            CustomerMessagingProfile.customer_id == int(survivor_id)
        )
    )
    loser_profile = db.scalar(
        select(CustomerMessagingProfile).where(
            CustomerMessagingProfile.customer_id == int(loser_id)
        )
    )
    if loser_profile is not None:
        if survivor_profile is None:
            loser_profile.customer_id = int(survivor_id)
        else:
            if loser_profile.opt_in and not survivor_profile.opt_in:
                survivor_profile.opt_in = True
                survivor_profile.opt_in_at = loser_profile.opt_in_at
                survivor_profile.consent_source = loser_profile.consent_source
            db.delete(loser_profile)
    for model in (MessageOutbox, MessageConversation):
        if hasattr(model, "customer_id"):
            db.execute(
                update(model)
                .where(model.customer_id == int(loser_id))
                .values(customer_id=int(survivor_id))
            )
    db.flush()


def count_orphan_company_bookings(db: Session, company_id: int) -> int:
    from modules.hotel.booking_models import HotelBooking

    return int(
        db.scalar(
            select(func.count())
            .select_from(HotelBooking)
            .where(
                HotelBooking.customer_id == int(company_id),
                HotelBooking.company_customer_id.is_(None),
            )
        )
        or 0
    )

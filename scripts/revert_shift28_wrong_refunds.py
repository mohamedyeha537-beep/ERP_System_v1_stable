#!/usr/bin/env python3
"""تصحيح استردادات كاش خاطئة — جلسة #28 (2026-09-03).

الاستردادات #1 (6070 من حجز شركة #5) و #2 (17 من حجز #15) كان يجب
ترحيلهما للمحفظة وليس صرفهما نقداً من درج الاستقبال.

الخطوات:
  1. عكس GL واستعادة paid_amount / إزالة سجل الاسترداد
  2. ترحيل الفائض إلى محفظة العميل/الشركة (ما كان يجب عند المغادرة)

الاستخدام:
  python scripts/revert_shift28_wrong_refunds.py --dry-run
  python scripts/revert_shift28_wrong_refunds.py --user-id 1
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")


def _import_all_models() -> None:
    import modules.authz.models  # noqa: F401
    import modules.catalog.models  # noqa: F401
    import modules.customers.models  # noqa: F401
    import modules.dashboard_notify.models  # noqa: F401
    import modules.delivery.models  # noqa: F401
    import modules.gl.models  # noqa: F401
    import modules.hotel.booking_models  # noqa: F401
    import modules.hotel.company_agreement_models  # noqa: F401
    import modules.hotel.models  # noqa: F401
    import modules.hotel.shift_models  # noqa: F401
    import modules.hr.models  # noqa: F401
    import modules.inventory.models  # noqa: F401
    import modules.kds.models  # noqa: F401
    import modules.marketing_room.models  # noqa: F401
    import modules.messaging.models  # noqa: F401
    import modules.notifications.models  # noqa: F401
    import modules.payments.models  # noqa: F401
    import modules.payments.purchase_advance_models  # noqa: F401
    import modules.payments.shift_handover_models  # noqa: F401
    import modules.payments.shift_variance_models  # noqa: F401
    import modules.payments.treasury_session_models  # noqa: F401
    import modules.pos_shifts.models  # noqa: F401
    import modules.printing.models  # noqa: F401
    import modules.refunds.models  # noqa: F401
    import modules.sales.models  # noqa: F401
    import modules.security.supervisor_otp  # noqa: F401
    import modules.settings.models  # noqa: F401
    import modules.seo.models  # noqa: F401
    import modules.shop.models  # noqa: F401
    import modules.sync.models  # noqa: F401
    import modules.web_marketing.models  # noqa: F401


_import_all_models()

from infra.db import get_session_factory  # noqa: E402
from modules.hotel.booking_models import (  # noqa: E402
    HotelBooking,
    HotelBookingPaymentRefund,
)
from modules.hotel.booking_service import (  # noqa: E402
    revert_hotel_booking_payment_refund,
    transfer_booking_overpay_to_customer_wallet,
)
from modules.hotel.shift_activity import compute_hotel_shift_activity  # noqa: E402
from modules.hotel.shift_close_rows import hotel_shift_expected_drawers  # noqa: E402
from modules.hotel.shift_models import HotelShift  # noqa: E402

# معرّفات الإنتاج من النسخة الاحتياطية 2026-09-03
REFUND_IDS = (1, 2)
BOOKING_IDS_WALLET = (5, 15)
SHIFT_ID = 28


def _ensure_wallet_customer(db, booking: HotelBooking) -> int | None:
    """عميل المحفظة: شركة/عميل مربوط، أو إنشاء سجل بالاسم إن الهاتف غير صالح."""
    from modules.customers.models import Customer, CustomerBusinessDomain, CustomerType
    from modules.hotel.booking_service import _overpay_wallet_customer_id

    existing = _overpay_wallet_customer_id(booking)
    if existing:
        return existing
    name = (booking.guest_name or booking.company_name or "").strip()
    if name:
        found = db.query(Customer).filter(Customer.name == name).first()
        if found is not None:
            booking.customer_id = int(found.id)
            return int(found.id)
    phone = (booking.guest_phone or booking.company_contact_phone or "").strip()
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) == 9 and digits.startswith("9"):
        digits = "0" + digits
    if len(digits) != 10:
        digits = f"09{int(booking.id):08d}"[-10:]
    cust = db.query(Customer).filter(Customer.phone == digits).first()
    if cust is None:
        cust = Customer(
            phone=digits,
            name=name or f"نزيل حجز {booking.reference}",
            customer_type=CustomerType.INDIVIDUAL,
            business_domain=CustomerBusinessDomain.HOTEL,
            notes=f"أُنشئ لتصحيح فائض حجز {booking.reference} (هاتف أصلي: {phone})",
        )
        db.add(cust)
        db.flush()
    booking.customer_id = int(cust.id)
    return int(cust.id)


def _print_refunds(db) -> None:
    print("=== استردادات مستهدفة ===")
    for rid in REFUND_IDS:
        ref = db.get(HotelBookingPaymentRefund, rid)
        if ref is None:
            print(f"  #{rid}: غير موجود")
            continue
        pay = ref.payment
        booking_id = pay.booking_id if pay else "?"
        print(
            f"  #{rid}: {ref.amount} د.ل — دفعة #{ref.payment_id} — "
            f"حجز #{booking_id} — جلسة #{ref.hotel_shift_id}"
        )


def _print_bookings(db) -> None:
    print("=== حجوزات قبل/بعد (حالة حالية) ===")
    for bid in BOOKING_IDS_WALLET:
        b = db.get(HotelBooking, bid)
        if b is None:
            print(f"  حجز #{bid}: غير موجود")
            continue
        from modules.hotel.folio import build_guest_account

        credit = build_guest_account(db, int(b.id)).amount_credit
        print(
            f"  #{bid} {b.reference}: paid={b.paid_amount} status={b.payment_status} "
            f"folio_credit={credit}"
        )


def _print_shift(db) -> None:
    sh = db.get(HotelShift, SHIFT_ID)
    if sh is None:
        print(f"جلسة #{SHIFT_ID}: غير موجودة")
        return
    end = sh.closed_at or datetime.now(timezone.utc)
    activity = compute_hotel_shift_activity(db, sh.opened_at, end)
    exp_cash, exp_bank, _, _ = hotel_shift_expected_drawers(db, sh, activity)
    print(
        f"=== جلسة #{SHIFT_ID} === opening_cash={sh.opening_cash} "
        f"expected_cash={exp_cash} expected_bank={exp_bank}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="تصحيح استردادات جلسة 28")
    parser.add_argument("--dry-run", action="store_true", help="تشخيص فقط بدون تعديل")
    parser.add_argument("--user-id", type=int, default=1, help="معرّف المستخدم المنفّذ")
    args = parser.parse_args()

    Session = get_session_factory()
    with Session() as db:
        print("--- قبل التصحيح ---")
        _print_refunds(db)
        _print_bookings(db)
        _print_shift(db)

        if args.dry_run:
            print("\n[dry-run] لم يُجرَ أي تعديل.")
            return 0

        reason = (
            "تصحيح: استرداد كاش خاطئ عند المغادرة — يُرحَّل للمحفظة بدلاً من الدرج"
        )
        for rid in REFUND_IDS:
            if db.get(HotelBookingPaymentRefund, rid) is None:
                print(f"• الاسترداد #{rid} غير موجود — تخطي العكس")
                continue
            revert_hotel_booking_payment_refund(
                db, rid, user_id=args.user_id, reason=reason
            )
            print(f"✓ عُكس الاسترداد #{rid}")

        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)

        for bid in BOOKING_IDS_WALLET:
            booking = db.get(HotelBooking, bid)
            if booking is None:
                print(f"⚠ حجز #{bid} غير موجود — تخطي المحفظة")
                continue
            wallet_id = _ensure_wallet_customer(db, booking)
            moved = transfer_booking_overpay_to_customer_wallet(
                db,
                booking,
                user_id=args.user_id,
                wallet_customer_id=wallet_id,
                note=f"تصحيح فائض حجز {booking.reference} — محفظة بدل استرداد كاش",
            )
            print(f"✓ حجز #{bid}: رُحِّل {moved} د.ل إلى المحفظة")

        db.commit()

        print("\n--- بعد التصحيح ---")
        _print_refunds(db)
        _print_bookings(db)
        _print_shift(db)

        sh = db.get(HotelShift, SHIFT_ID)
        if sh is not None:
            end = sh.closed_at or datetime.now(timezone.utc)
            activity = compute_hotel_shift_activity(db, sh.opened_at, end)
            exp_cash, _, _, _ = hotel_shift_expected_drawers(db, sh, activity)
            if exp_cash < Decimal("-0.001"):
                print(
                    f"\n⚠ تحذير: المتوقع نقداً ما زال سالباً ({exp_cash}). "
                    "راجع تحويلات التغذية REFUND_SETTLEMENT إن وُجدت."
                )
                return 1

    print("\nاكتمل التصحيح.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""تصحيح حجز رنا #76: احتساب ليلة 11 التي سُكنت فعلاً وتطبيق رصيد المحفظة."""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient

from app.main import create_app
from infra.db import get_session_factory, reset_engine
from modules.customers.models import Customer
from modules.hotel.audit import log_audit
from modules.hotel.booking_service import (
    _apply_stay_pricing,
    auto_cover_booking_wallets,
    get_booking,
)
from modules.hotel.folio import build_folio, clear_folio_cache


def main() -> None:
    reset_engine()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as db:
            booking = get_booking(db, 76)
            if booking is None:
                print("الحجز #76 غير موجود")
                return
            print(
                f"قبل: check_in={booking.check_in} first={booking.first_chargeable_night} "
                f"acc={booking.accommodation_total} paid={booking.paid_amount}"
            )
            cust = (
                db.get(Customer, int(booking.customer_id))
                if booking.customer_id
                else None
            )
            if cust:
                print(f"محفظة قبل: {cust.wallet_balance}")

            old_in = booking.check_in
            booking.check_in = date(2026, 9, 11)
            booking.first_chargeable_night = date(2026, 9, 11)
            if getattr(booking, "planned_check_in", None) is None:
                booking.planned_check_in = old_in
            _apply_stay_pricing(db, booking)
            log_audit(
                db,
                entity_type="booking",
                entity_id=booking.id,
                action="arrival_billing_adjust",
                field_name="check_in",
                old_value=str(old_in),
                new_value="2026-09-11",
                reason="تصحيح: وصول فعلي 11-09 والتسكين سُجّل مع فوترة من 12 (BOOKED_STAY)",
                user_id=None,
            )
            clear_folio_cache(db)
            print(
                f"بعد إعادة التسعير: check_in={booking.check_in} "
                f"first={booking.first_chargeable_night} acc={booking.accommodation_total}"
            )
            applied = auto_cover_booking_wallets(db, booking, user_id=None)
            db.refresh(booking)
            if cust:
                db.refresh(cust)
            clear_folio_cache(db)
            folio = build_folio(db, 76)
            print(f"خصم محفظة مطبّق: {applied}")
            print(
                f"folio total={folio.total} paid={folio.paid} bal={folio.balance} "
                f"booking.paid={booking.paid_amount}"
            )
            if cust:
                print(f"محفظة بعد: {cust.wallet_balance}")
            db.commit()
            print("تم الحفظ.")


if __name__ == "__main__":
    main()

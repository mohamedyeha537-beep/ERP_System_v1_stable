"""فحص محفظة شركة الاستثمار والحجوزات والمستحقات."""
from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from infra.db import get_session_factory, reset_engine
from modules.customers.models import Customer
from modules.hotel.booking_service import auto_cover_booking_wallets, get_booking
from modules.hotel.company_cost_categories import (
    booking_covered_codes,
    company_covers_extras,
)
from modules.hotel.folio import (
    build_folio,
    clear_folio_cache,
    folio_party_wallet_due,
)

CID = 127


def main() -> None:
    reset_engine()
    app = create_app()
    with TestClient(app):
        _run()


def _run() -> None:
    Session = get_session_factory()
    with Session() as db:
        company = db.get(Customer, CID)
        print("=== الشركة ===")
        print(
            f"id={company.id} name={company.company_name or company.name} "
            f"phone={company.phone} wallet={company.wallet_balance}"
        )

        bookings = db.execute(
            text(
                """
            SELECT b.id, b.reference, b.guest_name, b.booking_status, b.payment_status,
                   b.check_in, b.check_out, b.room_id, r.number AS room_no,
                   b.accommodation_total, b.discount_amount, b.paid_amount,
                   b.company_customer_id, b.customer_id, b.booking_payer,
                   b.stay_payer, b.extras_payer, b.company_covered_codes
            FROM hotel_bookings b
            LEFT JOIN hotel_rooms r ON r.id = b.room_id
            WHERE b.company_customer_id = :cid OR b.customer_id = :cid
               OR b.guest_phone = '0915266773'
            ORDER BY b.id
            """
            ),
            {"cid": CID},
        ).mappings().all()

        print(f"\n=== الحجوزات المرتبطة ({len(bookings)}) ===")
        clear_folio_cache(db)
        due_total = Decimal("0")
        coverable = Decimal("0")
        open_ids: list[int] = []

        for b in bookings:
            booking = get_booking(db, int(b["id"]))
            folio = build_folio(db, int(b["id"]))
            cov = booking_covered_codes(booking) if booking else []
            extras = company_covers_extras(booking) if booking else False
            due_co = (
                folio_party_wallet_due(db, booking, party="COMPANY")
                if booking
                else Decimal("0")
            )
            due_gu = (
                folio_party_wallet_due(db, booking, party="GUEST")
                if booking
                else Decimal("0")
            )
            bal = Decimal(str(folio.balance or 0))
            if bal > Decimal("0.0005"):
                due_total += bal
                open_ids.append(int(b["id"]))
            coverable += due_co

            print("---")
            print(
                f"#{b['id']} {b['reference']} room={b['room_no']} "
                f"status={b['booking_status']} pay={b['payment_status']}"
            )
            print(f"  dates {b['check_in']} -> {b['check_out']}")
            print(
                f"  acc={b['accommodation_total']} disc={b['discount_amount']} "
                f"paid={b['paid_amount']}"
            )
            print(
                f"  payer stay={b['stay_payer']} extras={b['extras_payer']} "
                f"booking={b['booking_payer']}"
            )
            print(f"  covered_raw={b['company_covered_codes']!r}")
            print(f"  covered={cov} extras_cover={extras}")
            print(
                f"  folio total={folio.total} paid={folio.paid} bal={folio.balance} "
                f"co={folio.company_total} gu={folio.guest_total} pos={folio.pos_charges}"
            )
            print(f"  wallet_due COMPANY={due_co} GUEST={due_gu}")

        print("\n=== ملخص قبل الخصم ===")
        print(f"رصيد المحفظة: {company.wallet_balance}")
        print(f"مجموع أرصدة الفوليو الموجبة: {due_total}")
        print(f"قابل للخصم من محفظة الشركة (حسب القواعد): {coverable}")
        print(f"حجوزات عليها متبقي: {open_ids}")

        print("\n=== تجربة auto_cover ===")
        applied_sum = Decimal("0")
        for bid in open_ids:
            booking = get_booking(db, bid)
            if booking is None:
                continue
            before_w = Decimal(str(company.wallet_balance or 0))
            before_bal = Decimal(str(build_folio(db, bid).balance or 0))
            applied = auto_cover_booking_wallets(db, booking, user_id=None)
            db.refresh(company)
            clear_folio_cache(db)
            after_bal = Decimal(str(build_folio(db, bid).balance or 0))
            after_w = Decimal(str(company.wallet_balance or 0))
            applied_sum += applied
            print(
                f"  booking #{bid}: applied={applied} "
                f"bal {before_bal} -> {after_bal} | wallet {before_w} -> {after_w}"
            )

        print(f"\nمجموع ما طُبّق في التجربة: {applied_sum}")
        print(f"رصيد المحفظة بعد التجربة (في الجلسة): {company.wallet_balance}")

        if applied_sum > Decimal("0.0005"):
            db.commit()
            print("تم حفظ الخصم في قاعدة البيانات المحلية.")
        else:
            db.rollback()
            print("لم يُخصم شيء — راجع القواعد أعلاه.")


if __name__ == "__main__":
    main()

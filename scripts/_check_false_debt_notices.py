"""تشخيص إشعارات دين وهمية بعد المغادرة للشقق 203/204/104/501."""
from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from infra.db import get_session_factory, reset_engine
from modules.hotel.folio import booking_balance_due, build_folio, clear_folio_cache
from modules.hotel.follow_up import clear_claim_wa_if_settled
from modules.hotel.booking_service import get_booking

ROOMS = ("203", "204", "104", "501")


def main() -> None:
    reset_engine()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as db:
            clear_folio_cache(db)
            print("=== أحدث حجوزات الشقق ===")
            rows = db.execute(
                text(
                    """
                SELECT b.id, b.reference, b.guest_name, b.guest_phone, b.booking_status,
                       b.payment_status, b.check_in, b.check_out, b.checked_out_at,
                       b.paid_amount, b.accommodation_total, b.discount_amount,
                       b.claim_wa_until_paid, b.follow_up_at, b.follow_up_note,
                       r.number AS room_no, b.customer_id, b.company_customer_id
                FROM hotel_bookings b
                JOIN hotel_rooms r ON r.id = b.room_id
                WHERE r.number IN ('203','204','104','501')
                ORDER BY r.number, b.id DESC
                """
                )
            ).mappings().all()

            by_room: dict[str, int] = {}
            for b in rows:
                rn = str(b["room_no"])
                by_room[rn] = by_room.get(rn, 0) + 1
                if by_room[rn] > 3:
                    continue
                due = booking_balance_due(db, int(b["id"]))
                folio = build_folio(db, int(b["id"]))
                print("---")
                print(
                    f"room={rn} #{b['id']} {b['reference']} {b['guest_name']} "
                    f"phone={b['guest_phone']}"
                )
                print(
                    f"  status={b['booking_status']} pay={b['payment_status']} "
                    f"{b['check_in']}->{b['check_out']} out_at={b['checked_out_at']}"
                )
                print(
                    f"  acc={b['accommodation_total']} paid={b['paid_amount']} "
                    f"folio_bal={folio.balance} due={due}"
                )
                print(
                    f"  claim_wa={b['claim_wa_until_paid']} follow_up_at={b['follow_up_at']} "
                    f"note={b['follow_up_note']!r}"
                )
                if (
                    b["booking_status"] in ("CHECKED_OUT", "CHECKED_IN")
                    and due <= Decimal("0.0005")
                    and b["claim_wa_until_paid"]
                ):
                    print("  >> تنبيه: تتبّع مطالبة مفعّل رغم عدم وجود متبقي")

            print("\n=== ذمم مفتوحة على هذه الشقق ===")
            debts = db.execute(
                text(
                    """
                SELECT d.id, d.booking_id, d.status, d.amount_original, d.amount_remaining,
                       r.number AS room_no, b.guest_name, b.booking_status, b.guest_phone
                FROM hotel_booking_debts d
                JOIN hotel_bookings b ON b.id = d.booking_id
                LEFT JOIN hotel_rooms r ON r.id = b.room_id
                WHERE r.number IN ('203','204','104','501')
                ORDER BY d.id DESC LIMIT 40
                """
                )
            ).mappings().all()
            if not debts:
                print("(لا توجد)")
            for d in debts:
                print(dict(d))

            print("\n=== رسائل مطالبة حديثة (outbox) ===")
            msgs = db.execute(
                text(
                    """
                SELECT id, phone, event_type, created_at, LEFT(body, 160) AS body_preview, status
                FROM message_outbox
                WHERE event_type IN (
                    'hotel.balance_claim','hotel.company_balance_summary',
                    'hotel.night_payment_due','HOTEL_BALANCE_CLAIM'
                )
                OR body LIKE '%متبقي%' OR body LIKE '%مديون%' OR body LIKE '%تسديد%'
                ORDER BY id DESC
                LIMIT 25
                """
                )
            ).mappings().all()
            if not msgs:
                # جرّب أسماء أعمدة بديلة
                cols = db.execute(text("SHOW COLUMNS FROM message_outbox")).fetchall()
                print("columns:", [c[0] for c in cols])
            for m in msgs:
                print(dict(m))

            print("\n=== تنظيف تجريبي: clear_claim_wa على حجوزات الشقق المغادرة بلا متبقي ===")
            cleared = 0
            for b in rows:
                if b["booking_status"] != "CHECKED_OUT":
                    continue
                due = booking_balance_due(db, int(b["id"]))
                if due > Decimal("0.0005"):
                    continue
                booking = get_booking(db, int(b["id"]))
                if booking is None:
                    continue
                before = bool(getattr(booking, "claim_wa_until_paid", False))
                clear_claim_wa_if_settled(db, booking)
                after = bool(getattr(booking, "claim_wa_until_paid", False))
                if before and not after:
                    cleared += 1
                    print(f"  cleared claim on booking #{booking.id} room={b['room_no']}")
            if cleared:
                db.commit()
                print(f"تم إيقاف تتبّع المطالبة على {cleared} حجزاً.")
            else:
                db.rollback()
                print("لا أعلام claim_wa بحاجة لمسح (أو clear لم يغيّر شيئاً).")

            print("\n=== عملاء بمحفظة > 0 (أعلى 15) ===")
            wallets = db.execute(
                text(
                    """
                SELECT id, name, company_name, phone, customer_type, wallet_balance
                FROM customers
                WHERE wallet_balance > 0.0005
                ORDER BY wallet_balance DESC
                LIMIT 15
                """
                )
            ).mappings().all()
            for w in wallets:
                print(dict(w))


if __name__ == "__main__":
    main()

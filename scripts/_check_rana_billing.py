"""تشخيص حجز رنا — لماذا الفوترة من 12 بدل 11."""
from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from infra.db import get_session_factory, reset_engine
from modules.hotel.folio import build_folio, clear_folio_cache


def main() -> None:
    reset_engine()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as db:
            rows = db.execute(
                text(
                    """
                SELECT b.id, b.reference, b.guest_name, b.guest_phone, b.booking_status,
                       b.check_in, b.check_out, b.check_in_time, b.check_out_time,
                       b.checked_in_at, b.checked_out_at,
                       b.first_chargeable_night, b.accommodation_total, b.discount_amount,
                       b.paid_amount, b.nightly_rate, b.internal_notes,
                       r.number AS room_no, b.customer_id
                FROM hotel_bookings b
                LEFT JOIN hotel_rooms r ON r.id = b.room_id
                WHERE b.reference = '2E60BCDA'
                   OR b.guest_name LIKE '%رنا%'
                   OR b.guest_phone LIKE '%943912660%'
                ORDER BY b.id DESC
                """
                )
            ).mappings().all()
            print("bookings", len(rows))
            for b in rows:
                print("===")
                for k, v in dict(b).items():
                    print(f"  {k}={v}")
                # ليالٍ محسوبة من التواريخ
                ci, co = b["check_in"], b["check_out"]
                fcn = b["first_chargeable_night"]
                print(
                    f"  calendar_nights(check_in->out)={(co - ci).days if ci and co else None} "
                    f"bill_nights(first_chargeable->out)="
                    f"{(co - fcn).days if fcn and co else None}"
                )
                clear_folio_cache(db)
                f = build_folio(db, int(b["id"]))
                print(
                    f"  folio total={f.total} paid={f.paid} bal={f.balance} "
                    f"acc={f.accommodation}"
                )
                audits = db.execute(
                    text(
                        """
                    SELECT id, action, field_name, old_value, new_value, reason,
                           created_at, user_id
                    FROM hotel_audit_logs
                    WHERE entity_type = 'booking' AND entity_id = :id
                    ORDER BY id
                    """
                    ),
                    {"id": b["id"]},
                ).mappings().all()
                print("  audits:")
                for a in audits:
                    print("   ", dict(a))

                # محفظة العميل
                if b["customer_id"]:
                    cust = db.execute(
                        text(
                            "SELECT id, name, wallet_balance FROM customers WHERE id=:id"
                        ),
                        {"id": b["customer_id"]},
                    ).mappings().first()
                    print("  customer:", dict(cust) if cust else None)
                    txns = db.execute(
                        text(
                            """
                        SELECT id, amount, note, created_at, booking_id
                        FROM customer_wallet_transactions
                        WHERE customer_id = :cid
                        ORDER BY id DESC LIMIT 15
                        """
                        ),
                        {"cid": b["customer_id"]},
                    ).mappings().all()
                    print("  wallet txns:")
                    for t in txns:
                        print("   ", dict(t))


if __name__ == "__main__":
    main()

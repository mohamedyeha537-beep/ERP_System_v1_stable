"""تشخيص فاتورة إفطار #3732 ولماذا وصل إشعار للنزيل."""
from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from infra.db import get_session_factory, reset_engine


def main() -> None:
    reset_engine()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as db:
            # اكتشاف أعمدة sales
            cols = [
                r[0]
                for r in db.execute(text("SHOW COLUMNS FROM sales")).all()
            ]
            print("sales cols sample:", cols[:40])

            sale = db.execute(
                text("SELECT * FROM sales WHERE id = 3732")
            ).mappings().first()
            print("sale 3732:", dict(sale) if sale else None)

            items = db.execute(
                text(
                    "SELECT id, product_id, product_name, quantity, unit_price, "
                    "line_total FROM sale_items WHERE sale_id = 3732"
                )
            ).mappings().all()
            print("items:", [dict(i) for i in items])

            rc = db.execute(
                text(
                    "SELECT * FROM hotel_room_charges WHERE sale_id = 3732"
                )
            ).mappings().all()
            print("room_charges:", [dict(r) for r in rc])

            # max sale id
            mx = db.execute(text("SELECT MAX(id) AS m FROM sales")).scalar()
            print("max sale id:", mx)

            # breakfast-related settings / flags
            for table in ("hotel_room_charges",):
                try:
                    c2 = [r[0] for r in db.execute(text(f"SHOW COLUMNS FROM {table}")).all()]
                    print(table, "cols:", c2)
                except Exception as e:
                    print(table, e)

            # guest / booking for room 501
            room = db.execute(
                text("SELECT id, number FROM hotel_rooms WHERE number = '501'")
            ).mappings().first()
            print("room:", dict(room) if room else None)
            if room:
                b = db.execute(
                    text(
                        """
                        SELECT id, reference, guest_name, booking_status, check_in, check_out
                        FROM hotel_bookings
                        WHERE room_id = :rid AND booking_status = 'CHECKED_IN'
                        ORDER BY id DESC LIMIT 3
                        """
                    ),
                    {"rid": room["id"]},
                ).mappings().all()
                print("bookings:", [dict(x) for x in b])

            # notification logs mentioning 3732
            for tbl in (
                "notification_logs",
                "notification_outbox",
                "whatsapp_messages",
                "hotel_audit_logs",
            ):
                try:
                    n = db.execute(
                        text(
                            f"SELECT COUNT(*) FROM {tbl} WHERE CAST(id AS CHAR) LIKE '%%' "
                        )
                    ).scalar()
                    print("table exists", tbl, "count*", n)
                except Exception:
                    print("no table", tbl)

            # search audit / notes
            audits = db.execute(
                text(
                    """
                    SELECT id, entity_type, entity_id, action, new_value, reason, created_at
                    FROM hotel_audit_logs
                    WHERE new_value LIKE '%3732%' OR reason LIKE '%3732%'
                       OR new_value LIKE '%إفطار%'
                    ORDER BY id DESC LIMIT 20
                    """
                )
            ).mappings().all()
            print("audits:", [dict(a) for a in audits])


if __name__ == "__main__":
    main()

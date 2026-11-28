# -*- coding: utf-8 -*-
import app.main  # noqa: F401
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker
from infra.db import get_engine

needle = "\u0645\u0634\u062a\u0631\u064a\u0627\u062a"  # مشتريات
db = sessionmaker(bind=get_engine())()
lines = []
rows = db.execute(
    text(
        """
        SELECT id, customer_type, name, company_name, phone, wallet_balance,
               points_balance, total_spent, visits_count, is_active, business_domain
        FROM customers
        WHERE company_name LIKE :q OR name LIKE :q
        ORDER BY id
        """
    ),
    {"q": f"%{needle}%"},
).all()
lines.append("CUSTOMERS")
for r in rows:
    lines.append("\t".join("" if v is None else str(v) for v in r))

ids = [int(r[0]) for r in rows]
id_list = ",".join(str(i) for i in ids) if ids else "0"
lines.append("BOOKINGS")
bks = db.execute(
    text(
        f"""
        SELECT id, reference, booking_status, guest_name, company_name,
               customer_id, company_customer_id, paid_amount, accommodation_total
        FROM hotel_bookings
        WHERE company_customer_id IN ({id_list}) OR customer_id IN ({id_list})
           OR company_name LIKE :q
        ORDER BY id DESC
        LIMIT 50
        """
    ),
    {"q": f"%{needle}%"},
).all()
for r in bks:
    lines.append("\t".join("" if v is None else str(v) for v in r))

lines.append("DEBTS")
debts = db.execute(
    text(
        f"""
        SELECT d.id, d.booking_id, d.amount, d.amount_remaining, d.status, d.reason,
               b.company_name, b.company_customer_id
        FROM hotel_booking_debts d
        JOIN hotel_bookings b ON b.id = d.booking_id
        WHERE b.company_customer_id IN ({id_list}) OR b.customer_id IN ({id_list})
           OR b.company_name LIKE :q
        ORDER BY d.id DESC
        LIMIT 40
        """
    ),
    {"q": f"%{needle}%"},
).all()
for r in debts:
    lines.append("\t".join("" if v is None else str(v) for v in r))

db.close()
Path("tools/_merge_lookup.txt").write_text("\n".join(lines), encoding="utf-8")
print("OK", len(lines))

# -*- coding: utf-8 -*-
"""تحليل أصل سجلات العجوزات في نسخة المراجعة."""
from __future__ import annotations

import pymysql

conn = pymysql.connect(
    host="127.0.0.1",
    user="root",
    password="",
    database="pos_backup_20260905",
    charset="utf8mb4",
)
cur = conn.cursor(pymysql.cursors.DictCursor)

print("=== العجوزات ===")
cur.execute(
    """
    SELECT v.id, v.ref, v.source_type, v.kind, v.claimed_amount, v.received_amount,
           v.difference, v.hotel_shift_id, v.note, v.created_at,
           fe.full_name_ar AS from_emp, te.full_name_ar AS to_emp
    FROM shift_variances v
    LEFT JOIN hr_employees fe ON fe.id=v.from_employee_id
    LEFT JOIN hr_employees te ON te.id=v.to_employee_id
    ORDER BY v.id
    """
)
for r in cur.fetchall():
    print(
        f"{r['ref']} | {r['created_at']} | {r['source_type']}/{r['kind']} | "
        f"claimed={r['claimed_amount']} recv={r['received_amount']} diff={r['difference']} | "
        f"shift={r['hotel_shift_id']} | {r['from_emp']} -> {r['to_emp']} | {r['note']}"
    )

print("\n=== ورديات مرتبطة ===")
cur.execute(
    """
    SELECT id, status, employee_id, opened_at, closed_at,
           opening_cash, opening_bank, expected_cash, expected_bank,
           counted_cash, counted_bank, cash_difference, bank_difference,
           cash_collected, bank_collected, close_destination
    FROM hotel_shifts
    WHERE id IN (3,7,26,27,29)
    ORDER BY id
    """
)
for r in cur.fetchall():
    print("--- shift", r["id"], r["status"], "emp", r["employee_id"])
    for k, v in r.items():
        if k not in ("id", "status", "employee_id"):
            print(f"  {k}: {v}")

print("\n=== تسليمات مرتبطة ===")
cur.execute(
    """
    SELECT h.*, fe.full_name_ar AS from_emp, te.full_name_ar AS to_emp
    FROM shift_handovers h
    LEFT JOIN hr_employees fe ON fe.id=h.from_employee_id
    LEFT JOIN hr_employees te ON te.id=h.to_employee_id
    WHERE h.ref IN ('HO-00001','HO-00009','HO-00011')
       OR h.hotel_shift_id IN (3,26,29)
    ORDER BY h.id
    """
)
for r in cur.fetchall():
    print(
        f"{r['ref']} | {r['status']} | shift={r['hotel_shift_id']} | "
        f"claimed C/B={r['claimed_cash']}/{r['claimed_bank']} | "
        f"recv C/B={r['received_cash']}/{r['received_bank']} | "
        f"{r['from_emp']} -> {r['to_emp']} | sent={r.get('sent_at')} conf={r.get('confirmed_at')} | {r.get('note')}"
    )

print("\n=== موظفو المغسلة/الاختبار ===")
cur.execute(
    "SELECT id, full_name_ar, is_active FROM hr_employees WHERE id IN (14,26,27) OR full_name_ar LIKE '%مغسل%' OR full_name_ar LIKE '%تجريب%'"
)
for r in cur.fetchall():
    print(r)

print("\n=== أرصدة محافظ الاستقبال/المصرف وقت تقريبي ===")
cur.execute(
    """
    SELECT id, name_ar, kind, can_receive, can_fund
    FROM payment_methods
    WHERE name_ar LIKE '%استقبال%' OR name_ar LIKE '%خزينة%' OR name_ar LIKE '%مغسل%'
    ORDER BY id
    """
)
for r in cur.fetchall():
    print(r)

conn.close()

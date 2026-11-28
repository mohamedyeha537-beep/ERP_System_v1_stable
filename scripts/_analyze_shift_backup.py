"""تحليل نسخة احتياطية لجلسة فندق سالبة الكاش."""
from __future__ import annotations

import re
import sys
from decimal import Decimal
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

BACKUP = Path(r"c:\Users\PIXEL\Downloads\كاش\pos-backup-20260903-151010.sql")


def extract_insert(table: str, text: str) -> str | None:
    m = re.search(rf"INSERT INTO `{table}` VALUES (.+?);", text, re.S)
    return m.group(1) if m else None


def main() -> None:
    text = BACKUP.read_text(encoding="utf-8", errors="replace")
    print("backup size", len(text))

    hs = extract_insert("hotel_shifts", text) or ""
    open_rows = [r for r in re.findall(r"\((\d+),.*?'OPEN'.*?\)", hs) if "'OPEN'" in r or ",'OPEN'," in r]
    # Better: split by ),( and find OPEN
    chunks = re.split(r"\),\(", hs.lstrip("(").rstrip(")"))
    for ch in chunks:
        if ",'OPEN'," in ch or ch.startswith("OPEN',") or ",'OPEN'" in ch:
            print("\n=== OPEN SHIFT ===")
            print(ch[:1200])
            sid_m = re.match(r"(\d+),", ch)
            if sid_m:
                shift_id = sid_m.group(1)
                print("shift_id=", shift_id)
                analyze_shift(text, shift_id)

    for amt in ("6087", "5677", "410.000", "2229", "1470", "759"):
        print(f"contains {amt}:", amt in text)

    print("\n--- bookings 5 and 15 ---")
    blob = extract_insert("hotel_bookings", text) or ""
    for ch in re.split(r"\),\(", blob.lstrip("(").rstrip(")")):
        if ch.startswith("5,") or ch.startswith("15,"):
            print(ch[:700])

    print("\n--- all payments booking 5 and 15 ---")
    pb = extract_insert("hotel_booking_payments", text) or ""
    for ch in re.split(r"\),\(", pb.lstrip("(").rstrip(")")):
        parts = ch.split(",", 2)
        if len(parts) >= 2 and parts[1] in ("5", "15"):
            print(ch)

    print("\n--- payment methods 24-26 ---")
    pm = extract_insert("payment_methods", text) or ""
    for ch in re.split(r"\),\(", pm.lstrip("(").rstrip(")")):
        if ch.startswith("24,") or ch.startswith("25,") or ch.startswith("26,"):
            print(ch)


def analyze_shift(text: str, shift_id: str) -> None:
    opened = "2026-09-03 06:36:34"
    print("window from", opened)

    def in_window(ch: str) -> bool:
        return opened[:10] in ch and "2026-09-03" in ch

    print("\n--- hotel_booking_payments shift", shift_id, "---")
    blob = extract_insert("hotel_booking_payments", text) or ""
    cash_total = bank_total = Decimal("0")

    for ch in re.split(r"\),\(", blob.lstrip("(").rstrip(")")):
        if f",{shift_id}," not in ch and not (f",{shift_id},NULL" in ch):
            continue
        # id,booking_id,amount,method_id,is_refund,note,user_id,created_at,...
        m = re.match(
            r"(\d+),(\d+),([\d.]+),(\d+),(\d+),",
            ch,
        )
        if not m:
            print("?", ch[:200])
            continue
        pid, bid, amt, mid, is_ref = m.groups()
        amt_d = Decimal(amt)
        sign = -amt_d if is_ref == "1" else amt_d
        if int(mid) == 25:
            cash_total += sign
            kind = "CASH"
        elif int(mid) == 26:
            bank_total += sign
            kind = "BANK"
        else:
            kind = f"pm#{mid}"
        print(f"  pay#{pid} booking#{bid} {sign} {kind} refund={is_ref} | {ch[ m.end():m.end()+80]}")

    print(f"  NET cash={cash_total} bank={bank_total}")

    print("\n--- purchases (expenses/refunds) today ---")
    pur = extract_insert("purchases", text) or ""
    for ch in re.split(r"\),\(", pur.lstrip("(").rstrip(")")):
        if "2026-09-03" not in ch:
            continue
        if "استرداد" in ch or "EXPENSE" in ch or ",25," in ch or ",26," in ch:
            if float(re.search(r",([\d.]+),", ch).group(1)) > 100 if re.search(r",([\d.]+),", ch) else False:
                print(ch[:600])

    print("\n--- disbursement / refund vouchers ---")
    for table in ("disbursement_vouchers", "hotel_disbursements", "payment_vouchers"):
        blob = extract_insert(table, text)
        if not blob:
            continue
        print("table", table)
        for ch in re.split(r"\),\(", blob.lstrip("(").rstrip(")")):
            if "2026-09-03" in ch:
                print(ch[:500])


if __name__ == "__main__":
    main()

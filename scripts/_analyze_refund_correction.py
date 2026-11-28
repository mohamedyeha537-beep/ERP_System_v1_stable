"""تحليل استردادات جلسة 28 لتحديد التصحيح المطلوب."""
from __future__ import annotations

import re
import sys
from decimal import Decimal
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

BACKUP = Path(r"c:\Users\PIXEL\Downloads\كاش\pos-backup-20260903-151010.sql")


def extract_insert(table: str, text: str) -> str:
    m = re.search(rf"INSERT INTO `{table}` VALUES (.+?);", text, re.S)
    return m.group(1) if m else ""


def main() -> None:
    text = BACKUP.read_text(encoding="utf-8", errors="replace")

    print("=== REFUNDS ===")
    blob = extract_insert("hotel_booking_payment_refunds", text)
    for ch in re.split(r"\),\(", blob.lstrip("(").rstrip(")")):
        print(ch)

    print("\n=== PAYMENTS (bookings 5,15) ===")
    pb = extract_insert("hotel_booking_payments", text)
    for ch in re.split(r"\),\(", pb.lstrip("(").rstrip(")")):
        parts = ch.split(",", 2)
        if len(parts) >= 2 and parts[1] in ("5", "15"):
            print(ch)

    print("\n=== BOOKING 15 SERVICES ===")
    for table in ("hotel_booking_services", "hotel_booking_charges"):
        blob = extract_insert(table, text)
        if not blob:
            continue
        for ch in re.split(r"\),\(", blob.lstrip("(").rstrip(")")):
            if ch.startswith("15,") or ",15," in ch[:20]:
                print(table, ch[:400])

    print("\n=== GL entries refund related ===")
    for ch in re.split(r"\),\(", extract_insert("gl_journal_entries", text).lstrip("(").rstrip(")")):
        if "refund" in ch.lower() or "استرداد" in ch or ",5," in ch[:30] or "booking_payment" in ch:
            if "2026-09-03" in ch or "hotel" in ch.lower():
                print(ch[:350])

    print("\n=== PAYMENT TRANSFERS Sep 3 hotel ===")
    for ch in re.split(r"\),\(", extract_insert("payment_transfers", text).lstrip("(").rstrip(")")):
        if "2026-09-03" in ch and ("17," in ch or "24," in ch or "18," in ch or "25," in ch):
            print(ch[:400])

    print("\n=== CUSTOMER company 112 (zain) ===")
    for ch in re.split(r"\),\(", extract_insert("customers", text).lstrip("(").rstrip(")")):
        if ch.startswith("112,") or ",112," in ch[:15]:
            print(ch[:500])

    print("\n=== ALL PAYMENTS SHIFT 28 window ===")
    for ch in re.split(r"\),\(", pb.lstrip("(").rstrip(")")):
        if "2026-09-03" in ch and ("',28," in ch or ",28,15" in ch):
            print(ch)


if __name__ == "__main__":
    main()

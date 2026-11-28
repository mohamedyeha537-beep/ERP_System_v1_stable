"""صيانة: إصلاح ربط عملاء الحجوزات — لا يُستدعى من GET."""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "إصلاح idempotent: مزامنة عملاء حجوزات الفندق "
            "(بديل آمن عن backfill داخل GET /admin/customers)."
        )
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=500,
        help="أقصى عدد حجوزات حديثة للمراجعة (افتراضي 500)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="عرض العدد المتوقع دون حفظ",
    )
    args = parser.parse_args(argv)

    from app.main import create_app
    from infra.db import get_session_factory
    from modules.customers.service import backfill_hotel_customers_from_bookings

    create_app()
    Session = get_session_factory()
    with Session() as db:
        if args.dry_run:
            # نفس المسار مع rollback
            n = backfill_hotel_customers_from_bookings(db, limit=max(1, int(args.limit)))
            db.rollback()
            print(f"dry-run: would update ~{n} customer/booking links")
            return 0
        n = backfill_hotel_customers_from_bookings(db, limit=max(1, int(args.limit)))
        db.commit()
        print(f"updated {n} customer/booking links")
    return 0


if __name__ == "__main__":
    sys.exit(main())

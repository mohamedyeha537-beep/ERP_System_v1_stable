"""صيانة: مزامنة نواقص ورديات POS — لا تُستدعى من GET."""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill/reconcile POS shift shortages (idempotent)."
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    from app.main import create_app
    from infra.db import get_session_factory
    from modules.pos_shifts.router_web import _ensure_shortage_db_schema
    from modules.pos_shifts.shortages import backfill_shortages_from_closed_shifts

    create_app()
    Session = get_session_factory()
    with Session() as db:
        _ensure_shortage_db_schema(db)
        n = backfill_shortages_from_closed_shifts(db)
        try:
            from modules.pos_shifts.loyalty_settlement import (
                reconcile_loyalty_false_shortages,
            )

            reconcile_loyalty_false_shortages(db)
        except Exception as exc:
            print(f"loyalty reconcile skipped: {exc}")
        if args.dry_run:
            db.rollback()
            print(f"dry-run: would sync shortages (backfill reported {n})")
            return 0
        db.commit()
        print(f"shortages backfill done (reported {n})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

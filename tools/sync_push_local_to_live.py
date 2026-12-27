"""إعادة طابور المحلي ودفعه إلى السيرفر المركزي (محلي → لايف فقط).

الاستخدام:
  .venv\\Scripts\\python.exe tools\\sync_push_local_to_live.py
  .venv\\Scripts\\python.exe tools\\sync_push_local_to_live.py --tables pos_shifts,hotel_shifts,hotel_rooms
  .venv\\Scripts\\python.exe tools\\sync_push_local_to_live.py --reset-failed-only
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="Push local tracked rows to live sync hub")
    parser.add_argument(
        "--tables",
        default="",
        help="Comma-separated table names (default: all TRACKED_TABLES)",
    )
    parser.add_argument(
        "--reset-failed-only",
        action="store_true",
        help="Only unpark failed events; do not queue a full snapshot",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=500,
        help="Max push cycles before stopping",
    )
    parser.add_argument(
        "--no-queue",
        action="store_true",
        help="Skip queue_full_snapshot (push whatever is already pending)",
    )
    args = parser.parse_args()

    from infra.model_registry import import_all_models

    import_all_models()
    from infra.db import get_session_factory
    from modules.sync import client
    from modules.sync.service import (
        TRACKED_TABLES,
        count_pending_events,
        queue_full_snapshot,
        reset_parked_sync_events,
    )

    tables = None
    if args.tables.strip():
        tables = {t.strip() for t in args.tables.split(",") if t.strip()}
        unknown = tables - TRACKED_TABLES
        if unknown:
            print("unknown tables:", ", ".join(sorted(unknown)))
            return 2

    db = get_session_factory()()
    try:
        reset_n = reset_parked_sync_events(db, table_names=tables)
        print(f"reset_parked={reset_n}")
        if args.reset_failed_only:
            return 0
        if not args.no_queue:
            queued = queue_full_snapshot(db, table_names=tables)
            print(f"queued={queued}")
        pending = count_pending_events(db)
        print(f"pending_start={pending}")
        total_acked = 0
        for cycle in range(1, args.max_cycles + 1):
            pending = count_pending_events(db)
            if pending <= 0:
                print(f"done cycles={cycle - 1} acked={total_acked}")
                break
            acked, err = client.push_pending(db)
            total_acked += int(acked or 0)
            print(f"cycle={cycle} acked={acked} pending={pending} err={err}")
            if err and not acked:
                print("stopping: push error with zero acks")
                return 1
            if not acked:
                time.sleep(1.0)
        else:
            print(f"stopped at max_cycles acked={total_acked} pending={count_pending_events(db)}")
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

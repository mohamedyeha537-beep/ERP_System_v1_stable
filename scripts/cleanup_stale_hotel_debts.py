#!/usr/bin/env python3
"""صيانة: تنظيف تنبيهات مستحقات الحجوزات الوهمية (folio متصفّر).

لا يُستدعى من مسارات GET — شغّله يدوياً أو عبر cron.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from app.db import SessionLocal
    from modules.hotel.booking_debts import cleanup_stale_debt_alerts

    db = SessionLocal()
    try:
        n = cleanup_stale_debt_alerts(db)
        db.commit()
        print(f"cleaned_stale_debt_alerts={n}")
        return 0
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

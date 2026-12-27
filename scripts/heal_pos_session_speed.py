"""استعادة سريعة لسرعة جلسة البيع (CLI).

الاستخدام:
  .venv\\Scripts\\python.exe scripts\\heal_pos_session_speed.py

أو من الإعدادات: /admin/settings → «استعادة سرعة جلسة البيع»
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from app.main import create_app
    from infra.db import get_session_factory
    from modules.sales.pos_speed_heal import heal_pos_session_speed
    from modules.settings.service import invalidate_settings_cache

    create_app()
    Session = get_session_factory()
    db = Session()
    try:
        result = heal_pos_session_speed(db)
        db.commit()
        invalidate_settings_cache()
        print(result.get("message_ar") or result)
        return 0
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"فشل الاستعادة: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

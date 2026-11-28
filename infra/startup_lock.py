"""قفل إقلاع متعدد العمال — يضمن أن البذور/الخلفية لا تتكرر بلا ضوابط."""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import text
from sqlalchemy.engine import Engine

from infra.database import is_mysql_url, is_postgresql_url, is_sqlite_url

log = logging.getLogger("pos.startup")


@contextmanager
def try_advisory_lock(engine: Engine, lock_name: str, *, timeout_sec: int = 0) -> Iterator[bool]:
    """يحاول الحصول على قفل استشاري. يُعيد True إن نجح.

    SQLite: دائماً True (عملية واحدة محلياً عادةً).
    MySQL: GET_LOCK / RELEASE_LOCK
    PostgreSQL: pg_try_advisory_lock / pg_advisory_unlock
    """
    url = str(engine.url)
    if is_sqlite_url(url):
        yield True
        return

    conn = engine.connect()
    acquired = False
    try:
        if is_mysql_url(url):
            row = conn.execute(
                text("SELECT GET_LOCK(:n, :t)"),
                {"n": lock_name[:64], "t": int(timeout_sec)},
            ).scalar()
            acquired = int(row or 0) == 1
        elif is_postgresql_url(url):
            # مفتاح ثابت من اسم القفل
            key = abs(hash(lock_name)) % (2**31 - 1)
            row = conn.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": key}
            ).scalar()
            acquired = bool(row)
        else:
            acquired = True

        yield acquired
    finally:
        try:
            if acquired:
                if is_mysql_url(url):
                    conn.execute(
                        text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name[:64]}
                    )
                elif is_postgresql_url(url):
                    key = abs(hash(lock_name)) % (2**31 - 1)
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
        except Exception:  # noqa: BLE001
            log.exception("failed to release startup lock %s", lock_name)
        conn.close()


def run_once_per_cluster(
    engine: Engine, lock_name: str, fn: Callable[[], None], *, label: str = ""
) -> bool:
    """يشغّل fn مرة واحدة عبر العنقود إن حصل على القفل. يُعيد True إن نُفِّذ."""
    with try_advisory_lock(engine, lock_name, timeout_sec=0) as ok:
        if not ok:
            log.info(
                "startup skip (%s): another worker holds lock %s",
                label or lock_name,
                lock_name,
            )
            return False
        fn()
        return True

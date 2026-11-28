"""ترقيع أعمدة QR وقنوات المنيو عند التشغيل."""
from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

LOG = logging.getLogger("order_qr.schema")


def _add_bool(conn, table: str, col: str, *, default: bool = True) -> bool:
    insp = inspect(conn)
    if table not in insp.get_table_names():
        return False
    cols = {c["name"] for c in insp.get_columns(table)}
    if col in cols:
        return False
    dialect = conn.engine.dialect.name
    if dialect == "mysql":
        ddl = f"TINYINT(1) NOT NULL DEFAULT {1 if default else 0}"
    elif dialect == "sqlite":
        ddl = f"BOOLEAN NOT NULL DEFAULT {1 if default else 0}"
    else:
        ddl = f"BOOLEAN NOT NULL DEFAULT {'TRUE' if default else 'FALSE'}"
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
    return True


def _add_varchar(conn, table: str, col: str, length: int = 48) -> bool:
    insp = inspect(conn)
    if table not in insp.get_table_names():
        return False
    cols = {c["name"] for c in insp.get_columns(table)}
    if col in cols:
        return False
    dialect = conn.engine.dialect.name
    null = "" if dialect == "sqlite" else " NULL"
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} VARCHAR({length}){null}"))
    return True


def ensure_order_qr_schema(engine: Engine) -> list[str]:
    added: list[str] = []
    try:
        with engine.begin() as conn:
            if _add_varchar(conn, "dining_tables", "qr_token", 48):
                added.append("dining_tables.qr_token")
            if _add_varchar(conn, "hotel_rooms", "qr_token", 48):
                added.append("hotel_rooms.qr_token")
            if _add_bool(conn, "product_categories", "show_in_table_menu", default=True):
                added.append("product_categories.show_in_table_menu")
            if _add_bool(conn, "product_categories", "show_in_room_menu", default=True):
                added.append("product_categories.show_in_room_menu")
        if added:
            LOG.info("order_qr schema: %s", ", ".join(added))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("ensure_order_qr_schema: %s", exc)
    return added

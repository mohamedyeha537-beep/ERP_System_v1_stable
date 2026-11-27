"""نقل الشقق والأصناف والعملاء من السيرفر إلى قاعدة الديسكتوب مرة واحدة."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session as ORMSession

from modules.sync.desktop_config import REFERENCE_TABLES, strip_reference_row
from modules.sync.models import SyncIncomingEvent
from modules.sync.service import (
    _model_for_table,
    _parse_dt,
    _serialize_record,
    apply_generic_event,
    now_utc,
)


def export_reference_snapshot(db: ORMSession, *, limit: int = 2000) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {}
    for name in REFERENCE_TABLES:
        model = _model_for_table(name)
        if model is None:
            tables[name] = []
            continue
        rows = db.scalars(select(model).limit(limit)).all()
        exported = []
        for row in rows:
            payload = json.loads(_serialize_record(row))
            payload.pop("lines", None)
            exported.append(strip_reference_row(name, payload))
        tables[name] = exported
    return tables


def apply_reference_snapshot(db: ORMSession, tables: dict) -> int:
    """يكتب الصفوف محلياً دون إعادة رفعها إلى السيرفر.

    يطبّق كل الجداول القادمة من السحابة (بالإضافة لترتيب REFERENCE_TABLES).
    للشقق: لا يُمسّ physical_status/guest_name حتى لا تُلغى مغادرة محلية.
    """
    applied = 0
    ordered: list[str] = []
    for name in REFERENCE_TABLES:
        if name not in ordered:
            ordered.append(name)
    for name in (tables or {}):
        if name not in ordered:
            ordered.append(name)

    db.info["_sync_processing"] = True
    try:
        for name in ordered:
            for row in (tables or {}).get(name) or []:
                if not isinstance(row, dict) or row.get("id") is None:
                    continue
                cleaned = strip_reference_row(name, row)
                row_updated = _parse_dt(cleaned.get("updated_at")) or now_utc()
                event = SyncIncomingEvent(
                    event_id=f"desktop-boot-{name}-{cleaned.get('id')}",
                    site_id="desktop-bootstrap",
                    action="UPDATE",
                    table_name=name,
                    record_id=str(cleaned.get("id")),
                    payload_json=json.dumps(cleaned, ensure_ascii=False),
                    source_updated_at=row_updated,
                )
                try:
                    with db.begin_nested():
                        ok, _msg = apply_generic_event(db, event)
                        if ok:
                            applied += 1
                except Exception:
                    continue
    finally:
        db.info["_sync_processing"] = False
    return applied

"""جمع الصفحات العامة القابلة للفحص من وكلاء SEO — يفوّض إلى page_registry."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from modules.seo.page_registry import list_registry_pages


def list_public_pages(db: Session) -> list[dict[str, Any]]:
    return list_registry_pages(db)


def get_public_page_detail(db: Session, page_key: str) -> dict[str, Any] | None:
    """page_key من list_public_pages أو معرف رقمي لـ seo_pages."""
    pages = list_public_pages(db)
    for p in pages:
        if str(p["id"]) == str(page_key):
            entity = None
            if p.get("entity_type") and p.get("entity_id"):
                from modules.seo.entity_seo import load_entity, read_seo_snapshot

                ent = load_entity(db, p["entity_type"], int(p["entity_id"]))
                if ent is not None:
                    entity = {
                        "type": p["entity_type"],
                        "id": p["entity_id"],
                        "seo": read_seo_snapshot(ent),
                    }
            return {**p, "source_entity": entity}
    try:
        pid = int(page_key)
    except (TypeError, ValueError):
        return None
    from modules.seo.models import SeoPage

    row = db.get(SeoPage, pid)
    if not row:
        return None
    entity = None
    if row.entity_type and row.entity_id:
        from modules.seo.entity_seo import load_entity, read_seo_snapshot

        ent = load_entity(db, row.entity_type, int(row.entity_id))
        if ent is not None:
            entity = {
                "type": row.entity_type,
                "id": row.entity_id,
                "seo": read_seo_snapshot(ent),
            }
    return {
        "id": row.id,
        "environment": row.environment,
        "url": row.url,
        "page_type": row.page_type,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "title": row.title,
        "meta_description": row.meta_description,
        "h1": row.h1,
        "language": row.language,
        "source_entity": entity,
    }

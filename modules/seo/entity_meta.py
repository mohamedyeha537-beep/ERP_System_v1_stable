"""دمج SEO الكيان (opt-in) فوق إعدادات السطح — بدون تغيير HTML إن كانت الحقول فارغة."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from modules.seo.entity_seo import load_entity, read_seo_snapshot


def _nonempty_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def resolve_entity_seo_overrides(
    db: Session,
    *,
    entity_type: str | None,
    entity_id: int | None,
) -> dict[str, Any]:
    """يُرجع فقط الحقول ذات القيمة غير الفارغة من seo_* على الكيان."""
    entity = load_entity(db, entity_type, entity_id)
    if entity is None:
        return {}
    snap = read_seo_snapshot(entity)
    out: dict[str, Any] = {}

    title = _nonempty_str(snap.get("seo_title"))
    if title:
        out["page_title"] = title
        out["meta_title"] = title
        out["og_title"] = title

    desc = _nonempty_str(snap.get("seo_description"))
    if desc:
        out["meta_description"] = desc
        out["og_description"] = desc

    og_title = _nonempty_str(snap.get("seo_og_title"))
    if og_title:
        out["og_title"] = og_title

    og_desc = _nonempty_str(snap.get("seo_og_description"))
    if og_desc:
        out["og_description"] = og_desc

    og_image = _nonempty_str(snap.get("seo_og_image"))
    if og_image:
        out["og_image_url"] = og_image

    canonical = _nonempty_str(snap.get("seo_canonical_url"))
    if canonical:
        out["canonical_url"] = canonical

    keywords = _nonempty_str(snap.get("seo_keywords"))
    if keywords:
        out["meta_keywords"] = keywords

    if "seo_indexable" in snap and snap.get("seo_indexable") is False:
        out["robots"] = "noindex,nofollow"

    schema_json = _nonempty_str(snap.get("seo_schema_json"))
    if schema_json:
        out["entity_schema_json"] = schema_json

    h1 = _nonempty_str(snap.get("seo_h1"))
    if h1:
        out["h1"] = h1

    return out


def apply_entity_overrides(base_cfg: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """يدمج overrides غير الفارغة فوق إعداد السطح الحالي."""
    if not overrides:
        return base_cfg
    merged = dict(base_cfg)
    for key, val in overrides.items():
        if key == "entity_schema_json":
            continue
        if val is None:
            continue
        if isinstance(val, str) and not val.strip():
            continue
        merged[key] = val
    return merged

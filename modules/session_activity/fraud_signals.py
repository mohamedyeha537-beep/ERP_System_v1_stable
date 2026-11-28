"""كشف إشارات تلاعب بسيطة من سجل نشاط الجلسة (تنبيه أدمن)."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.session_activity.models import (
    ACTION_LINE_ADD,
    ACTION_LINE_REMOVE,
    ACTION_VOID,
    DOMAIN_RESTAURANT,
    SessionActivityEvent,
)


@dataclass(frozen=True)
class FraudSignalHit:
    signal: str
    meaning: str
    count: int
    detail: str


def _meta(ev: SessionActivityEvent) -> dict:
    raw = ev.meta_json or ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _sale_key(ev: SessionActivityEvent) -> int | None:
    if ev.entity_type == "sale" and ev.entity_id:
        return int(ev.entity_id)
    meta = _meta(ev)
    sid = meta.get("sale_id")
    if sid is not None:
        try:
            return int(sid)
        except (TypeError, ValueError):
            return None
    return None


def scan_restaurant_fraud_signals(
    db: Session,
    *,
    since: datetime | None = None,
    limit_events: int = 800,
) -> list[FraudSignalHit]:
    """يفحص أحداث المطعم الأخيرة ويُرجع إشارات مرتفعة التكرار."""
    if since is None:
        since = datetime.now(timezone.utc) - timedelta(days=7)
    rows = list(
        db.scalars(
            select(SessionActivityEvent)
            .where(
                SessionActivityEvent.domain == DOMAIN_RESTAURANT,
                SessionActivityEvent.created_at >= since,
            )
            .order_by(SessionActivityEvent.id.desc())
            .limit(limit_events)
        ).all()
    )
    hits: list[FraudSignalHit] = []

    void_by_user: Counter[int] = Counter()
    for ev in rows:
        action = (ev.action or "").strip().lower()
        uid = int(ev.actor_user_id) if ev.actor_user_id else 0
        if action == ACTION_VOID:
            if uid:
                void_by_user[uid] += 1

    for uid, cnt in void_by_user.most_common(5):
        if cnt >= 8:
            hits.append(
                FraudSignalHit(
                    signal="إلغاءات متكررة بعد المطبخ",
                    meaning="قد يشير لتواطؤ PIN أو طمس مبيعات",
                    count=cnt,
                    detail=f"المستخدم #{uid}: {cnt} إلغاء خلال الفترة",
                )
            )

    by_sale: dict[int, set[str]] = defaultdict(set)
    for ev in rows:
        sid = _sale_key(ev)
        if sid is None:
            continue
        by_sale[sid].add((ev.action or "").strip().lower())

    flip_count = 0
    for actions in by_sale.values():
        has_add = ACTION_LINE_ADD in actions or "add" in actions
        has_remove = (
            ACTION_LINE_REMOVE in actions
            or ACTION_VOID in actions
            or "remove" in actions
        )
        if has_add and has_remove:
            flip_count += 1
    if flip_count >= 5:
        hits.append(
            FraudSignalHit(
                signal="إضافة ثم حذف/إلغاء على نفس الفاتورة",
                meaning="إخفاء مبيعات / تجربة تلاعب بالدرج",
                count=flip_count,
                detail=f"{flip_count} فواتير فيها إضافة وحذف خلال الفترة",
            )
        )

    return hits

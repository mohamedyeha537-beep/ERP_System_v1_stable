"""تجميد لقطة بنود أمر التجهيز للتحقق من التعديلات اللاحقة."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from modules.sales.models import Sale, SaleLine


def _qty(v: Any) -> str:
    return str(Decimal(str(v or 0)).quantize(Decimal("0.0001")))


def _money(v: Any) -> str:
    return str(Decimal(str(v or 0)).quantize(Decimal("0.001")))


def _line_name(line: SaleLine) -> str:
    product = getattr(line, "product", None)
    if product is not None:
        return (getattr(product, "name_ar", None) or "").strip() or f"#{line.product_id}"
    return f"#{line.product_id}"


def build_prep_snapshot(sale: Sale, *, source: str) -> dict[str, Any]:
    lines_out: list[dict[str, Any]] = []
    for ln in sorted(sale.lines or [], key=lambda x: int(x.id or 0)):
        lines_out.append(
            {
                "line_id": int(ln.id) if ln.id is not None else None,
                "product_id": int(ln.product_id),
                "name_ar": _line_name(ln),
                "qty": _qty(ln.quantity),
                "unit_price": _money(ln.unit_price),
                "line_total": _money(ln.line_total),
            }
        )
    return {
        "source": (source or "unknown").strip()[:40],
        "at": datetime.now(timezone.utc).isoformat(),
        "sale_id": int(sale.id),
        "total": _money(sale.total),
        "lines": lines_out,
    }


def parse_prep_snapshot(raw: str | None) -> dict[str, Any] | None:
    if not raw or not str(raw).strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def fingerprint_from_snapshot(snap: dict[str, Any] | None) -> tuple[tuple[int, str, str], ...]:
    if not snap:
        return ()
    rows: list[tuple[int, str, str]] = []
    for ln in snap.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        try:
            pid = int(ln.get("product_id") or 0)
        except (TypeError, ValueError):
            continue
        rows.append((pid, _qty(ln.get("qty")), _money(ln.get("unit_price"))))
    return tuple(sorted(rows))


def fingerprint_from_sale(sale: Sale) -> tuple[tuple[int, str, str], ...]:
    rows = [
        (int(ln.product_id), _qty(ln.quantity), _money(ln.unit_price))
        for ln in (sale.lines or [])
    ]
    return tuple(sorted(rows))


@dataclass(frozen=True)
class PrepDivergence:
    diverged: bool
    snapshot: dict[str, Any] | None
    snapshot_at: datetime | None
    snapshot_source: str | None
    snapshot_total: str | None
    current_total: str
    snapshot_lines: list[dict[str, Any]]
    current_summary: str


def sale_prep_divergence(sale: Sale) -> PrepDivergence:
    snap = parse_prep_snapshot(getattr(sale, "kitchen_prep_snapshot_json", None))
    snap_at = getattr(sale, "kitchen_prep_snapshot_at", None)
    source = None
    snap_total = None
    snap_lines: list[dict[str, Any]] = []
    if snap:
        source = str(snap.get("source") or "") or None
        snap_total = str(snap.get("total") or "") or None
        snap_lines = [ln for ln in (snap.get("lines") or []) if isinstance(ln, dict)]
        if snap_at is None and snap.get("at"):
            try:
                snap_at = datetime.fromisoformat(str(snap["at"]))
            except ValueError:
                snap_at = None
    diverged = bool(snap) and fingerprint_from_snapshot(snap) != fingerprint_from_sale(sale)
    if diverged:
        summary = "البنود الحالية تختلف عن لقطة أمر التجهيز الأول"
    elif snap:
        summary = "البنود مطابقة للقطة أمر التجهيز الأول"
    else:
        summary = "لا توجد لقطة أمر تجهيز محفوظة لهذا الطلب"
    return PrepDivergence(
        diverged=diverged,
        snapshot=snap,
        snapshot_at=snap_at,
        snapshot_source=source,
        snapshot_total=snap_total,
        current_total=_money(sale.total),
        snapshot_lines=snap_lines,
        current_summary=summary,
    )


def ensure_prep_snapshot(
    db: Session,
    sale: Sale,
    *,
    source: str,
    user_id: int | None = None,
) -> bool:
    """يحفظ أول لقطة فقط (لا تُستبدل). يعيد True إذا حُفظت الآن."""
    existing = getattr(sale, "kitchen_prep_snapshot_json", None)
    if existing and str(existing).strip():
        return False
    if not sale.lines:
        return False
    payload = build_prep_snapshot(sale, source=source)
    sale.kitchen_prep_snapshot_json = json.dumps(payload, ensure_ascii=False)
    sale.kitchen_prep_snapshot_at = datetime.now(timezone.utc)
    db.flush()
    try:
        from modules.sales.service import _log_pos_cart_event

        _log_pos_cart_event(
            db,
            sale,
            action="prep_snapshot",
            summary_ar=(
                f"لقطة أمر تجهيز محفوظة ({source}) — "
                f"{len(payload['lines'])} بند · إجمالي {payload['total']}"
            ),
            entity_type="sale",
            entity_id=int(sale.id),
            after=payload,
            user_id=user_id,
        )
    except Exception:  # noqa: BLE001
        pass
    return True


def list_sale_cart_events(db: Session, sale_id: int, *, limit: int = 80) -> list[Any]:
    """أحداث سلة/تعديل مرتبطة بالفاتورة من سجل نشاط الجلسة."""
    from modules.session_activity.models import DOMAIN_RESTAURANT, SessionActivityEvent

    sid = int(sale_id)
    needle = f'%"sale_id": {sid}%'
    needle2 = f'%"sale_id":{sid}%'
    stmt = (
        select(SessionActivityEvent)
        .where(SessionActivityEvent.domain == DOMAIN_RESTAURANT)
        .where(
            or_(
                SessionActivityEvent.meta_json.like(needle),
                SessionActivityEvent.meta_json.like(needle2),
                (SessionActivityEvent.entity_type == "sale")
                & (SessionActivityEvent.entity_id == sid),
            )
        )
        .order_by(SessionActivityEvent.id.asc())
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def source_label_ar(source: str | None) -> str:
    s = (source or "").strip()
    return {
        "kitchen_send": "عند الإرسال للمطبخ",
        "prebill_print": "عند أول طباعة أمر تجهيز",
        "kitchen_print": "عند طباعة ورقة المطبخ",
    }.get(s, s or "—")

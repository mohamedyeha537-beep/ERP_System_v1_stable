"""إشعار عند إلغاء طلب من جلسة البيع — داخل النظام (جرس لوحة التحكم)، مع واتساب اختياري."""
from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.sales.models import Sale, SaleLine
from modules.settings.service import get_bool, get_setting

log = logging.getLogger("sales.cancel_notify")

CANCEL_NOTIFY_PHONE_SETTING = "pos_order_cancel_whatsapp_phone"
DEFAULT_CANCEL_NOTIFY_PHONE = "0917122552"
# system | whatsapp | both — الافتراضي: إشعار النظام فقط
CANCEL_NOTIFY_CHANNEL_SETTING = "pos_order_cancel_notify_channel"
DEFAULT_CANCEL_NOTIFY_CHANNEL = "system"


def resolve_cancel_notify_channel(db: Session) -> str:
    raw = (
        get_setting(db, CANCEL_NOTIFY_CHANNEL_SETTING, DEFAULT_CANCEL_NOTIFY_CHANNEL)
        or DEFAULT_CANCEL_NOTIFY_CHANNEL
    ).strip().lower()
    if raw in ("system", "whatsapp", "both"):
        return raw
    return DEFAULT_CANCEL_NOTIFY_CHANNEL


def resolve_cancel_notify_phone(db: Session) -> str:
    raw = (get_setting(db, CANCEL_NOTIFY_PHONE_SETTING, "") or "").strip()
    if raw:
        return raw.split(",")[0].strip()
    return DEFAULT_CANCEL_NOTIFY_PHONE


def _load_sale_with_lines(db: Session, sale: Sale) -> Sale:
    sid = int(sale.id)
    loaded = db.scalar(
        select(Sale)
        .where(Sale.id == sid)
        .options(
            selectinload(Sale.lines).selectinload(SaleLine.product),
            selectinload(Sale.table),
            selectinload(Sale.customer),
        )
    )
    return loaded or sale


def _context_label(sale: Sale) -> str:
    ctx = getattr(sale, "context_type", None)
    ctx_val = str(getattr(ctx, "value", None) or ctx or "").upper()
    if ctx_val == "TABLE":
        if getattr(sale, "table", None) is not None:
            return f"طاولة {(sale.table.name_ar or '').strip() or sale.table_id}"
        if getattr(sale, "table_id", None):
            return f"طاولة {sale.table_id}"
        return "طاولة"
    if ctx_val == "ROOM":
        return "شقة"
    if ctx_val == "EXTERNAL":
        ext = getattr(sale, "external_order_type", None)
        ext_v = str(getattr(ext, "value", None) or ext or "").upper()
        return {"DELIVERY": "توصيل", "PICKUP": "استلام"}.get(ext_v, "خارجي")
    return "طلب"


def _lines_summary(sale: Sale, *, max_items: int = 8) -> str:
    rows: list[str] = []
    lines = list(getattr(sale, "lines", None) or [])
    for line in lines[:max_items]:
        pname = ""
        if getattr(line, "product", None) is not None:
            pname = (line.product.name_ar or "").strip()
        if not pname:
            pname = f"صنف #{getattr(line, 'product_id', '?')}"
        qty = Decimal(str(line.quantity or 0)).quantize(Decimal("0.001"))
        rows.append(f"{pname}×{qty}")
    extra = len(lines) - max_items
    text = "، ".join(rows) if rows else "بدون أصناف"
    if extra > 0:
        text += f" +{extra}"
    return text


def build_pos_cancel_whatsapp_body(
    sale: Sale,
    *,
    cancelled_at_label: str,
    reason: str = "",
    cashier_label: str = "",
) -> str:
    where = _context_label(sale)
    lines_out: list[str] = []
    for line in list(getattr(sale, "lines", None) or []):
        pname = ""
        if getattr(line, "product", None) is not None:
            pname = (line.product.name_ar or "").strip()
        if not pname:
            pname = f"صنف #{getattr(line, 'product_id', '?')}"
        qty = Decimal(str(line.quantity or 0)).quantize(Decimal("0.001"))
        line_total = Decimal(str(line.line_total or 0)).quantize(Decimal("0.001"))
        note = (getattr(line, "line_note", None) or "").strip()
        row = f"• {pname} × {qty} = {line_total} د.ل"
        if note:
            row += f"\n  ↳ {note}"
        lines_out.append(row)
    lines_txt = "\n".join(lines_out) if lines_out else "• (لا توجد أصناف)"
    total = Decimal(str(sale.total or 0)).quantize(Decimal("0.001"))

    body = (
        f"🚫 *إلغاء طلب من نقطة البيع*\n"
        f"الطلب: *#{sale.id}*\n"
        f"السياق: {where}\n"
        f"وقت الإلغاء: {cancelled_at_label}\n"
    )
    if cashier_label:
        body += f"بواسطة: {cashier_label}\n"
    if (reason or "").strip():
        body += f"السبب: {(reason or '').strip()}\n"
    body += f"\n*محتوى الطلب:*\n{lines_txt}\n"
    body += f"\n*الإجمالي: {total} د.ل*"
    return body[:4000]


def build_pos_cancel_system_note(
    sale: Sale,
    *,
    cancelled_at_label: str,
    reason: str = "",
    cashier_label: str = "",
) -> str:
    """ملاحظة قصيرة لمركز إشعارات النظام (حد 255) — الأصناف أولاً بعد رقم الطلب."""
    total = Decimal(str(sale.total or 0)).quantize(Decimal("0.001"))
    where = _context_label(sale)
    items = _lines_summary(sale)
    parts = [
        f"إلغاء طلب #{sale.id}",
        f"الأصناف: {items}",
        where,
        f"{total} د.ل",
    ]
    if cashier_label:
        parts.append(cashier_label)
    if (reason or "").strip():
        parts.append((reason or "").strip()[:40])
    parts.append(cancelled_at_label)
    note = " — ".join(parts)
    return note[:255]


def _notify_system(
    db: Session,
    sale: Sale,
    *,
    cancelled_at_label: str,
    reason: str,
    cashier_label: str,
) -> None:
    from modules.dashboard_notify.activity_hub import invalidate_bell_cache
    from modules.dashboard_notify.constants import POS
    from modules.dashboard_notify.service import record_activity

    note = build_pos_cancel_system_note(
        sale,
        cancelled_at_label=cancelled_at_label,
        reason=reason,
        cashier_label=cashier_label,
    )
    record_activity(
        db,
        POS,
        event_type="order_cancelled",
        ref_id=int(sale.id),
        note=note,
    )
    invalidate_bell_cache()


def _notify_whatsapp(
    db: Session,
    sale: Sale,
    *,
    cancelled_at_label: str,
    reason: str,
    cashier_label: str,
) -> None:
    if not get_bool(db, "messaging_enabled", False):
        log.info("cancel WA skipped: messaging disabled (sale=%s)", getattr(sale, "id", None))
        return
    from modules.messaging.models import MessageChannel
    from modules.messaging.outbox import enqueue_message, send_outbox_item_now
    from modules.messaging.phone_utils import normalize_whatsapp_phone

    phone_raw = resolve_cancel_notify_phone(db)
    cc = (get_setting(db, "messaging_country_code", "218") or "218").strip()
    phone = normalize_whatsapp_phone(phone_raw, country_code=cc)
    if len(phone) < 8:
        log.warning("cancel WA skipped: invalid phone %r", phone_raw)
        return
    body = build_pos_cancel_whatsapp_body(
        sale,
        cancelled_at_label=cancelled_at_label,
        reason=reason,
        cashier_label=cashier_label,
    )
    row = enqueue_message(
        db,
        body=body,
        channel=MessageChannel.WHATSAPP.value,
        phone=phone,
        event_type="pos.order_cancelled",
        meta={
            "sale_id": int(sale.id),
            "kind": "pos_order_cancel",
            "reason": (reason or "")[:200],
        },
    )
    db.flush()
    send_outbox_item_now(db, row)


def notify_pos_order_cancelled(
    db: Session,
    sale: Sale,
    *,
    reason: str = "",
    cashier_label: str = "",
) -> None:
    """إشعار إلغاء الطلب — النظام افتراضياً، واتساب إن فُعّل في الإعداد."""
    try:
        from app.datetime_local import format_local_dt, now_local

        sale = _load_sale_with_lines(db, sale)
        if not list(getattr(sale, "lines", None) or []):
            log.info("cancel notify skipped: empty sale #%s", getattr(sale, "id", None))
            return

        when = format_local_dt(now_local(), "%Y-%m-%d %H:%M:%S")
        channel = resolve_cancel_notify_channel(db)
        if channel in ("system", "both"):
            _notify_system(
                db,
                sale,
                cancelled_at_label=when,
                reason=reason,
                cashier_label=cashier_label,
            )
        if channel in ("whatsapp", "both"):
            _notify_whatsapp(
                db,
                sale,
                cancelled_at_label=when,
                reason=reason,
                cashier_label=cashier_label,
            )
    except Exception:  # noqa: BLE001
        log.exception("cancel notify failed for sale %s", getattr(sale, "id", None))

"""استعادة سرعة جلسة البيع — إعدادات آمنة يمكن إعادة تطبيقها فوراً."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.sales.models import Sale, SaleSource, SaleStatus
from modules.sales.order_policy import KEY_KDS_POLL
from modules.settings.service import get_int, set_setting

# فاصل استطلاع أخف من الافتراضي (15) عند ظهور البطء مجدداً.
HEAL_POLL_SEC = 30


def cancel_all_empty_pos_drafts(db: Session) -> int:
    """يلغي كل مسودات POS الفارغة غير المُرسَلة (كل الكاشيرين)."""
    rows = list(
        db.scalars(
            select(Sale)
            .where(
                Sale.status == SaleStatus.DRAFT,
                Sale.source == SaleSource.POS,
                Sale.sent_to_kitchen_at.is_(None),
            )
            .options(selectinload(Sale.lines))
        ).all()
    )
    cancelled = 0
    for s in rows:
        if s.lines:
            continue
        s.status = SaleStatus.CANCELLED
        cancelled += 1
    if cancelled:
        db.flush()
    return cancelled


def heal_pos_session_speed(db: Session) -> dict[str, Any]:
    """يعيد ضبط استطلاع POS ويمسح المسودات الفارغة العالقة.

    لا يغيّر بيانات المبيعات المكتملة. آمن لإعادة التشغيل في أي وقت.
    """
    prev = max(5, int(get_int(db, KEY_KDS_POLL, 15) or 15))
    set_setting(db, KEY_KDS_POLL, str(HEAL_POLL_SEC))
    cancelled = int(cancel_all_empty_pos_drafts(db) or 0)
    return {
        "ok": True,
        "prev_kds_poll_sec": prev,
        "kds_poll_sec": HEAL_POLL_SEC,
        "cancelled_empty_drafts": cancelled,
        "message_ar": (
            f"تم ضبط تحديث نقطة البيع إلى {HEAL_POLL_SEC} ثانية "
            f"ومسح {cancelled} مسودة فارغة عالقة."
        ),
    }

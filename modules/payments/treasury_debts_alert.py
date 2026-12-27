"""شارات وتنبيهات الديون/الذمم لأمين الخزينة — خفيفة + كاش قصير."""
from __future__ import annotations

import time
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

_ALERT_CACHE: tuple[float, dict] | None = None
_ALERT_TTL_SEC = 45.0


def invalidate_treasury_debts_alert() -> None:
    global _ALERT_CACHE
    _ALERT_CACHE = None


def treasury_debts_alert(db: Session) -> dict:
    """ملخص سريع لذمم الحجوزات — للشارة واللوحة (بدون بناء فوليو)."""
    global _ALERT_CACHE
    now = time.monotonic()
    if _ALERT_CACHE is not None and (now - _ALERT_CACHE[0]) < _ALERT_TTL_SEC:
        return dict(_ALERT_CACHE[1])

    hotel_count = 0
    hotel_total = Decimal("0")
    try:
        from modules.hotel.booking_debts import debts_nav_badge_count
        from modules.hotel.booking_models import HotelBookingDebt, HotelBookingDebtStatus

        hotel_count = int(debts_nav_badge_count(db) or 0)
        rem = func.coalesce(HotelBookingDebt.amount_remaining, HotelBookingDebt.amount)
        raw = db.scalar(
            select(func.coalesce(func.sum(rem), 0)).where(
                HotelBookingDebt.status == HotelBookingDebtStatus.OPEN,
                rem > Decimal("0.0005"),
            )
        )
        hotel_total = Decimal(str(raw or 0)).quantize(Decimal("0.001"))
    except Exception:  # noqa: BLE001
        hotel_count = 0
        hotel_total = Decimal("0")

    meal_guest = Decimal("0")
    meal_breakfast = Decimal("0")
    meal_all = Decimal("0")
    meal_guest_n = 0
    meal_breakfast_n = 0
    try:
        from modules.hotel.settle_index import load_meal_claim_summary

        claim = load_meal_claim_summary(db)
        meal_guest = claim.guest_total
        meal_breakfast = claim.breakfast_total
        meal_all = claim.all_total
        meal_guest_n = int(claim.guest_count)
        meal_breakfast_n = int(claim.breakfast_count)
    except Exception:  # noqa: BLE001
        pass

    meal_pending = meal_all > Decimal("0.0005")
    data = {
        "hotel_count": hotel_count,
        "hotel_total": hotel_total,
        "meal_guest_total": meal_guest,
        "meal_breakfast_total": meal_breakfast,
        "meal_all_total": meal_all,
        "meal_guest_count": meal_guest_n,
        "meal_breakfast_count": meal_breakfast_n,
        "meal_has_pending": meal_pending,
        # شارة ذمم الحجوزات فقط — وجبات الشقق لها بطاقة مستقلة في وضع المطعم
        "has_alert": hotel_count > 0 or hotel_total > Decimal("0.0005"),
        "badge": hotel_count,
    }
    _ALERT_CACHE = (now, dict(data))
    return data

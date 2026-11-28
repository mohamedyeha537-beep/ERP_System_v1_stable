"""حدود فرق العد عند إقفال جلسة الفندق — قابلة للضبط من الإعدادات."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session


def _dec_setting(db: Session | None, key: str, default: str) -> Decimal:
    if db is None:
        return Decimal(default)
    from modules.settings.service import get_setting

    raw = (get_setting(db, key, default) or default).strip()
    try:
        return Decimal(str(raw)).quantize(Decimal("0.001"))
    except Exception:
        return Decimal(default)


def per_leg_variance_limit(db: Session | None, expected: Decimal) -> Decimal:
    """أقصى فرق مسموح لكل من كاش/مصرف (د.ل)."""
    abs_cap = _dec_setting(db, "hotel_shift_close_variance_max", "150")
    pct = _dec_setting(db, "hotel_shift_close_variance_pct", "3") / Decimal("100")
    exp = abs(Decimal(str(expected or 0))).quantize(Decimal("0.001"))
    if exp <= Decimal("0.0005"):
        # متوقع ≈ 0 — لا يُقبل معدود كبير (خطأ إدخال شائع)
        return min(abs_cap, Decimal("50.000"))
    relative = (exp * pct + Decimal("25")).quantize(Decimal("0.001"))
    floor = Decimal("25.000")
    return min(abs_cap, max(floor, relative))


def admin_override_variance_limit(db: Session | None, expected: Decimal) -> Decimal:
    """حد أوسع عند اعتماد الأدمن للمعدود (لا يزال يمنع الكوارث)."""
    base = per_leg_variance_limit(db, expected)
    exp = abs(Decimal(str(expected or 0))).quantize(Decimal("0.001"))
    wide = max(Decimal("500.000"), (exp * Decimal("0.15") + Decimal("100")).quantize(Decimal("0.001")))
    return max(base, min(Decimal("2000.000"), wide))

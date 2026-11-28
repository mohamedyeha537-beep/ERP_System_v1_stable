"""حساب خصم/إعفاء أدمن على ليالٍ محددة من الحجز."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


OVERRIDE_MODES = ("special", "free_nights", "free_all")


@dataclass(frozen=True)
class AdminStayOverride:
    mode: str
    apply_nights: int
    special_rate: Decimal
    catalog_rate: Decimal
    stay_nights: int
    admin_discount: Decimal
    charged_total: Decimal
    catalog_total: Decimal
    label_ar: str


def normalize_override_mode(raw: str | None) -> str:
    m = (raw or "").strip().lower()
    if m in OVERRIDE_MODES:
        return m
    return "special"


def compute_admin_stay_override(
    *,
    catalog_rate: Decimal | str | float,
    stay_nights: int | float,
    mode: str | None,
    apply_nights: int | str | None,
    special_rate: Decimal | str | float | None,
) -> AdminStayOverride:
    """يُرجع خصم الأدمن بحيث تبقى قيمة الإقامة القياسية كما هي ويُخصم الإعفاء كـ discount."""
    catalog = Decimal(str(catalog_rate or 0)).quantize(Decimal("0.001"))
    nights = max(0, int(stay_nights or 0))
    if nights <= 0:
        raise ValueError("عدد ليالي الإقامة غير صالح.")
    if catalog <= 0:
        raise ValueError("سعر الشقة القياسي غير صالح.")

    mode_s = normalize_override_mode(mode)
    try:
        want = int(str(apply_nights if apply_nights is not None else nights).strip() or nights)
    except (TypeError, ValueError) as exc:
        raise ValueError("عدد الليالي المشمولة غير صالح.") from exc

    if mode_s == "free_all":
        want = nights
        rate = Decimal("0.000")
    elif mode_s == "free_nights":
        rate = Decimal("0.000")
    else:
        try:
            rate = Decimal(str(special_rate if special_rate is not None else "")).quantize(
                Decimal("0.001")
            )
        except Exception as exc:  # noqa: BLE001
            raise ValueError("السعر الخاص غير صالح.") from exc
        if rate < 0:
            raise ValueError("السعر الخاص لا يمكن أن يكون سالباً.")

    if want < 1:
        raise ValueError("حدد ليلة واحدة على الأقل لتطبيق الخصم/الإعفاء.")
    if want > nights:
        raise ValueError(f"عدد الليالي المشمولة ({want}) أكبر من مدة الإقامة ({nights}).")
    if rate > catalog:
        raise ValueError("السعر الخاص أعلى من سعر الشقة — هذا زيادة لا خصم.")

    catalog_total = (catalog * Decimal(nights)).quantize(Decimal("0.001"))
    charged = (
        rate * Decimal(want) + catalog * Decimal(nights - want)
    ).quantize(Decimal("0.001"))
    admin_disc = (catalog_total - charged).quantize(Decimal("0.001"))
    if admin_disc <= Decimal("0.0005") and mode_s == "special" and rate == catalog:
        raise ValueError("السعر الخاص مطابق للسعر القياسي — لا تغيير.")

    if mode_s == "free_all":
        label = "حجز مجاني بالكامل (إعفاء أدمن)"
    elif mode_s == "free_nights" or rate == 0:
        label = (
            f"ليلة مجانية × {want}"
            if want == 1
            else f"{want} ليالٍ مجانية (إعفاء أدمن)"
        )
    else:
        label = (
            f"سعر خاص {rate} د.ل على {want} "
            + ("ليلة" if want == 1 else "ليالٍ")
        )

    return AdminStayOverride(
        mode=mode_s,
        apply_nights=want,
        special_rate=rate,
        catalog_rate=catalog,
        stay_nights=nights,
        admin_discount=admin_disc,
        charged_total=charged,
        catalog_total=catalog_total,
        label_ar=label,
    )

"""One-off: غرفة→شقة, ديون→مستحقات in hotel UI strings (protects مديونية, غرفة النوم, etc.)."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PATHS = [
    ROOT / "app" / "templates" / "hotel",
    ROOT / "app" / "templates" / "admin_hotel_rooms.html",
    ROOT / "app" / "templates" / "hotel_settle_index.html",
    ROOT / "app" / "templates" / "hotel_settle_room.html",
    ROOT / "app" / "templates" / "reports_hotel_balances.html",
    ROOT / "modules" / "hotel",
]

PROTECT = {
    "__BEDROOM__": "غرفة النوم",
    "__BEDROOMS_COUNT__": "عدد الغرف",
    "__MADYUNIYA__": "مديونية",
    "__MARKETING_ROOM__": "غرفة التسويق",
}

# booking_detail: keep DB legacy name checks (غرفة 104 in old data)
BOOKING_DETAIL_LEGACY_MARKERS = [
    ("__BD_LEGACY_EQ_SPACE__", "('غرفة ' ~"),
    ("__BD_LEGACY_EQ__", "('غرفة' ~"),
    ("__BD_LEGACY_START__", 'startswith("غرفة")'),
    ("__BD_LEGACY_REPLACE__", "replace('غرفة', 'شقة'"),
]


def protect(text: str) -> str:
    for token, phrase in PROTECT.items():
        text = text.replace(phrase, token)
    return text


def restore(text: str) -> str:
    for token, phrase in PROTECT.items():
        text = text.replace(token, phrase)
    return text


def apply_debt_terms(text: str) -> str:
    text = protect(text)
    # Longer phrases first
    pairs = [
        ("تتبّع الديون", "تتبّع المستحقات"),
        ("سجل ديون", "سجل مستحقات"),
        ("ديون الحجز", "مستحقات الحجز"),
        ("ديون المغادرة", "مستحقات المغادرة"),
        ("ديون العملاء", "مستحقات العملاء"),
        ("ديون مفتوحة", "مستحقات مفتوحة"),
        ("ديون مُرحّلة", "مستحقات مُرحّلة"),
        ("حساب الديون", "حساب المستحقات"),
        ("تفاصيل الديون", "تفاصيل المستحقات"),
        ("تتبع الديون", "تتبع المستحقات"),
        ("تنبيه ديون", "تنبيه مستحقات"),
        ("ديون الإقامة", "مستحقات الإقامة"),
        ("ديون المغسلة", "مستحقات المغسلة"),
        ("ديون المطعم", "مستحقات المطعم"),
        ("ديون إقامة", "مستحقات إقامة"),
        ("ديون مغسلة", "مستحقات مغسلة"),
        ("ديون مطعم", "مستحقات مطعم"),
        ("لا ديون", "لا مستحقات"),
        ("عرض الديون", "عرض المستحقات"),
        ("صفحة الديون", "صفحة المستحقات"),
        ("الديون", "المستحقات"),
        ("ديون", "مستحقات"),
        ("تتبّع الدين", "تتبّع المستحق"),
        ("تتبع الدين", "تتبع المستحق"),
        ("ملاحظة الدين", "ملاحظة المستحق"),
        ("سجل دين", "سجل مستحق"),
        ("شطب الدين", "شطب المستحق"),
        ("تسجيل الدين", "تسجيل المستحق"),
        ("إجمالي الدين", "إجمالي المستحق"),
        ("الدين", "المستحق"),
        ("دين مطعم", "مستحق مطعم"),
        ("دين فندق", "مستحق فندق"),
        ("دين أثناء", "مستحق أثناء"),
        ("دين على", "مستحق على"),
        ("دين غير", "مستحق غير"),
        ("كدين", "كمستحق"),
        (" دين ", " مستحق "),
        ("دين مفتوح", "مستحق مفتوح"),
        ("ترحيل دين", "ترحيل مستحق"),
        ("هذا هو الدين", "هذا هو المستحق"),
    ]
    for old, new in pairs:
        text = text.replace(old, new)
    return restore(text)


def apply_room_terms(text: str) -> str:
    text = protect(text)
    pairs = [
        ("أنواع الغرف", "أنواع الشقق"),
        ("قائمة الغرف", "قائمة الشقق"),
        ("صفحة الغرفة", "صفحة الشقة"),
        ("تسوية الغرفة", "تسوية الشقة"),
        ("حساب الغرفة", "حساب الشقة"),
        ("وجبات الغرفة", "وجبات الشقة"),
        ("مطعم / غرفة", "مطعم / شقة"),
        ("غرفة +", "شقة +"),
        ("+ غرفة", "+ شقة"),
        ("ربط بغرفة", "ربط بشقة"),
        ("غير مربوطة بغرفة", "غير مربوطة بشقة"),
        ("رقم الغرفة", "رقم الشقة"),
        ("نوع الغرفة", "نوع الشقة"),
        ("نوع غرفة", "نوع شقة"),
        ("تغيير غرفة", "تغيير شقة"),
        ("تعيين غرفة", "تعيين شقة"),
        ("سعر الغرفة", "سعر الشقة"),
        ("فواتير الغرفة", "فواتير الشقة"),
        ("قيد الغرفة", "قيد الشقة"),
        ("على الغرفة", "على الشقة"),
        ("هذه الغرفة", "هذه الشقة"),
        ("الغرفة الجديدة", "الشقة الجديدة"),
        ("الغرفة المحددة", "الشقة المحددة"),
        ("الغرفة مشغولة", "الشقة مشغولة"),
        ("الغرفة محجوزة", "الشقة محجوزة"),
        ("الغرفة غير", "الشقة غير"),
        ("الغرفة ليست", "الشقة ليست"),
        ("الغرفة بدون", "الشقة بدون"),
        ("الغرفة / الشقة", "الشقة"),
        ("الغرفة", "الشقة"),
        ("غرفة مزدوجة", "شقة مزدوجة"),
        ("غرفة مفردة", "شقة مفردة"),
        ("طلبات غرفة", "طلبات شقة"),
        ("مستحق طلبات غرفة", "مستحق طلبات شقة"),
        ("بغرفة", "بشقة"),
        ("للغرفة", "للشقة"),
        ("غرفة ", "شقة "),
        ("'غرفة'", "'شقة'"),
        ('"غرفة"', '"شقة"'),
        ("غرفة'", "شقة'"),
        ("غرفة.", "شقة."),
        ("غرفة،", "شقة،"),
        ("غرفة)", "شقة)"),
        ("غرفة\n", "شقة\n"),
        ("أي غرفة", "أي شقة"),
        ("كل غرفة", "كل شقة"),
        ("غرف ", "شقق "),
    ]
    for old, new in pairs:
        text = text.replace(old, new)
    # Table header «الغرفة» already handled; standalone «غرفة» at EOL
    text = re.sub(r"غرفة(?=[\"'<]|$)", "شقة", text)
    return restore(text)


def transform(text: str) -> str:
    return apply_room_terms(apply_debt_terms(text))


def iter_files():
    seen: set[Path] = set()
    for p in PATHS:
        if p.is_file():
            if p.suffix in {".html", ".py"} and p not in seen:
                seen.add(p)
                yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.suffix in {".html", ".py"} and f not in seen:
                    seen.add(f)
                    yield f


def _prepare_booking_detail(text: str) -> str:
    for token, phrase in BOOKING_DETAIL_LEGACY_MARKERS:
        text = text.replace(phrase, token)
    return text


def _restore_booking_detail(text: str) -> str:
    for token, phrase in BOOKING_DETAIL_LEGACY_MARKERS:
        text = text.replace(token, phrase)
    return text


def main() -> None:
    changed = []
    for path in iter_files():
        raw = path.read_text(encoding="utf-8")
        is_bd = path.name == "booking_detail.html"
        prepared = _prepare_booking_detail(raw) if is_bd else raw
        new = transform(prepared)
        if is_bd:
            new = _restore_booking_detail(new)
        if new != raw:
            path.write_text(new, encoding="utf-8")
            changed.append(path.relative_to(ROOT))
    print(f"Updated {len(changed)} files:")
    for p in changed:
        print(f"  - {p}")


if __name__ == "__main__":
    main()

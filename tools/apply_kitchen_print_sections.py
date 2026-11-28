"""تطبيق تقسيمة طباعة المطبخ: 3 أقسام فقط.

القواعد (حسب سياسة المطعم):
  - مشروبات (DRINKS): كل فئات/أصناف شجرة «المقهى»
  - معجنات (PASTA): «البيتزا» والباقيت فقط
  - مشويات (GRILL): كل باقي أصناف المطعم (برجر، شوربة، مقبلات، لحوم، أسماك، باستا…)

التشغيل على المحلي أو الأونلاين حسب DATABASE_URL في .env:

  .venv\\Scripts\\python.exe tools\\apply_kitchen_print_sections.py
  .venv\\Scripts\\python.exe tools\\apply_kitchen_print_sections.py --dry-run
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# تعطيل تلوث ZKBioTime قبل استيراد التطبيق
import os

os.environ.pop("PYTHONHOME", None)
os.environ.pop("PYTHONPATH", None)


def _norm(text: str) -> str:
    import re

    t = (text or "").strip().lower()
    return re.sub(r"\s+", " ", t)


def _is_baguette_name(name: str) -> bool:
    """باقيت كصنف — وليس تطابق جزئي داخل «سباقيتي»."""
    if any(x in name for x in ("سباقيت", "سباغي", "سباجيت", "spaghetti")):
        return False
    return any(k in name for k in ("باقيت", "باجيت", "baguette"))


def _is_cafe_branch(cat, by_id: dict) -> bool:
    cur = cat
    while cur is not None:
        name = _norm(cur.name_ar or "")
        if name in ("المقهى", "مقهى") or "مقهى" in name or "مقه" == name:
            return True
        if "كافيه" in name or "كافي" in name:
            return True
        if cur.parent_id and cur.parent_id in by_id:
            cur = by_id[cur.parent_id]
        else:
            break
    return False


def _is_pastry_branch(cat, by_id: dict) -> bool:
    """بيتزا + باقيت فقط — ليس الباستا/المكرونة/سباقيتي."""
    cur = cat
    while cur is not None:
        name = _norm(cur.name_ar or "")
        if "بيتز" in name or "pizza" in name:
            return True
        if _is_baguette_name(name):
            return True
        if cur.parent_id and cur.parent_id in by_id:
            cur = by_id[cur.parent_id]
        else:
            break
    return False


def apply_sections(*, dry_run: bool = False) -> dict[str, int]:
    from app.main import app  # noqa: F401 — تحميل كل النماذج
    from infra.db import get_session_factory
    from modules.catalog.models import Product, ProductCategory
    from modules.kds.sections_seed import ensure_default_kitchen_sections
    from modules.printing.models import KitchenSection
    from sqlalchemy import select

    _ = app
    sf = get_session_factory()
    db = sf()
    stats = {
        "sections_active": 0,
        "sections_disabled": 0,
        "categories": 0,
        "products": 0,
    }
    try:
        ensure_default_kitchen_sections(db)
        sections = {
            s.code: s
            for s in db.scalars(select(KitchenSection)).all()
        }
        for code in ("DRINKS", "GRILL", "PASTA"):
            if code not in sections:
                raise SystemExit(f"قسم مفقود: {code}")
            if not sections[code].is_active:
                sections[code].is_active = True
                stats["sections_active"] += 1
        # إبقاء 3 أقسام طباعة فقط
        for code, sec in sections.items():
            if code in ("DRINKS", "GRILL", "PASTA"):
                continue
            if sec.is_active:
                sec.is_active = False
                stats["sections_disabled"] += 1

        drinks_id = int(sections["DRINKS"].id)
        grill_id = int(sections["GRILL"].id)
        pasta_id = int(sections["PASTA"].id)
        sections["PASTA"].name = "معجنات"
        sections["DRINKS"].name = "مشروبات"
        sections["GRILL"].name = "مشويات"

        cats = list(db.scalars(select(ProductCategory).order_by(ProductCategory.id)).all())
        by_id = {c.id: c for c in cats}

        for cat in cats:
            if _is_cafe_branch(cat, by_id):
                target = drinks_id
            elif _is_pastry_branch(cat, by_id):
                target = pasta_id
            else:
                # جذر المقهى فقط أعلاه؛ باقي الشجرة (مطعم/عروض/…) → مشويات
                # إلا إن كانت فئة بلا منيو بيع وتبقى بدون قسم
                name = _norm(cat.name_ar or "")
                if cat.parent_id is None and name in ("المطعم",):
                    target = grill_id
                elif cat.parent_id is None and name not in ("المقهى",) and "مقهى" not in name:
                    # عروض / إضافات / إفطار — مشويات كافتراضي للطباعة إن طُبعت
                    target = grill_id
                else:
                    target = grill_id
            if cat.kitchen_section_id != target:
                cat.kitchen_section_id = target
                stats["categories"] += 1

        # المنتجات: فرض القسم من الفئة؛ بلا فئة → مشويات (إلا بيتزا/باقيت بالاسم)
        products = list(db.scalars(select(Product)).all())
        for p in products:
            target = grill_id
            if p.category_id and p.category_id in by_id:
                cat = by_id[p.category_id]
                if _is_cafe_branch(cat, by_id):
                    target = drinks_id
                elif _is_pastry_branch(cat, by_id):
                    target = pasta_id
                else:
                    target = grill_id
            pname = _norm(p.name_ar or "")
            if _is_baguette_name(pname):
                target = pasta_id
            elif "بيتز" in pname and target != drinks_id:
                target = pasta_id
            if p.kitchen_section_id != target:
                p.kitchen_section_id = target
                stats["products"] += 1

        if dry_run:
            db.rollback()
            print("DRY-RUN — لم يُحفظ شيء")
        else:
            db.commit()
            print("تم الحفظ في قاعدة البيانات الحالية")
        return stats
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="تطبيق تقسيمة طباعة المطبخ (3 أقسام)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="عرض النتيجة دون حفظ",
    )
    args = parser.parse_args()
    stats = apply_sections(dry_run=args.dry_run)
    print(
        "نتيجة:",
        f"أقسام مفعّلة={stats['sections_active']}",
        f"أقسام معطّلة={stats['sections_disabled']}",
        f"فئات محدّثة={stats['categories']}",
        f"أصناف محدّثة={stats['products']}",
    )
    print(
        "القواعد: المقهى→مشروبات | البيتزا/باقيت→معجنات | الباقي→مشويات"
    )


if __name__ == "__main__":
    main()

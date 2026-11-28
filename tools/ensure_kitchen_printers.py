"""ضمان طابعات الأقسام الثلاث + الربط (محلي أو أونلاين حسب DATABASE_URL).

ينشئ/يحدّث:
  DRINKS → local_printer_key=drinks
  GRILL  → local_printer_key=grill
  PASTA  → local_printer_key=pasta  (جاهزة حتى قبل توصيل الطابعة الفعلية)

الاستخدام:
  .venv\\Scripts\\python.exe tools\\ensure_kitchen_printers.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.pop("PYTHONHOME", None)
os.environ.pop("PYTHONPATH", None)

# code, name_ar, local_printer_key
_PRINTERS: tuple[tuple[str, str, str], ...] = (
    ("DRINKS", "طابعة مشروبات", "drinks"),
    ("GRILL", "طابعة الشواء", "grill"),
    ("PASTA", "طابعة معجنات", "pasta"),
)

# section_code → printer_code
_SECTION_PRINTER: dict[str, str] = {
    "DRINKS": "DRINKS",
    "GRILL": "GRILL",
    "PASTA": "PASTA",
}


def main() -> None:
    from app.main import app  # noqa: F401
    from infra.db import get_session_factory
    from modules.kds.sections_seed import ensure_default_kitchen_sections
    from modules.printing.models import KitchenSection, PrintAgent, Printer, PrinterConnectionType
    from sqlalchemy import select

    _ = app
    db = get_session_factory()()
    try:
        agent = db.scalars(
            select(PrintAgent).where(PrintAgent.is_active.is_(True)).order_by(PrintAgent.id)
        ).first()
        if agent is None:
            raise SystemExit("لا يوجد وكيل طباعة نشط — أنشئ واحداً من /admin/printing/agents")

        ensure_default_kitchen_sections(db)
        printers_by_code: dict[str, Printer] = {}
        for code, name, key in _PRINTERS:
            p = db.scalars(select(Printer).where(Printer.code == code)).first()
            if p is None:
                # توافق مع سجل قديم برمز PIZZA للمعجنات
                if code == "PASTA":
                    p = db.scalars(select(Printer).where(Printer.code == "PIZZA")).first()
                if p is None:
                    p = Printer(
                        name=name,
                        code=code,
                        connection_type=PrinterConnectionType.LOCAL_AGENT,
                        agent_id=agent.id,
                        local_printer_key=key,
                        is_active=True,
                    )
                    db.add(p)
                    db.flush()
                    print(f"+ طابعة جديدة: {code} key={key}")
                else:
                    p.code = "PASTA"
                    print(f"~ تحديث رمز PIZZA → PASTA")
            p.name = name
            p.local_printer_key = key
            p.agent_id = agent.id
            p.connection_type = PrinterConnectionType.LOCAL_AGENT
            p.is_active = True
            printers_by_code[code] = p

        for sec in db.scalars(select(KitchenSection)).all():
            want = _SECTION_PRINTER.get(sec.code)
            if want and want in printers_by_code:
                sec.is_active = True
                sec.printer_id = printers_by_code[want].id
                print(f"= قسم {sec.code} → طابعة {want} (id={sec.printer_id})")
            elif sec.code in ("SALAD", "PASAT", "CASHIER"):
                sec.is_active = False

        db.commit()
        print("تم الحفظ. مفاتيح الوكيل: drinks / grill / pasta")
        print(
            "لاحقاً في ويندوز: أضف طابعة باسم pasta ثم أعد تشغيل الوكيل فقط — بلا رفع جديد."
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()

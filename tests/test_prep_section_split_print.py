"""فصل أوامر التجهيز حسب القسم بلا أسعار؛ الفاتورة النهائية تبقى مسعّرة."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from modules.printing import service as printing_service
from modules.printing.receipt_text import build_sale_receipt_text
from modules.printing.service import build_kitchen_ticket_text
from modules.sales.models import SaleContext


def test_kitchen_ticket_text_has_no_prices():
    sale = SimpleNamespace(id=42, table=SimpleNamespace(name_ar="طاولة 1"))
    lines = [
        SimpleNamespace(
            product=SimpleNamespace(name_ar="ستيك"),
            quantity=Decimal("2"),
            line_note="",
            unit_price=Decimal("50"),
            line_total=Decimal("100"),
        ),
        SimpleNamespace(
            product=SimpleNamespace(name_ar="عصير"),
            quantity=Decimal("1"),
            line_note="ثلج",
            unit_price=Decimal("5"),
            line_total=Decimal("5"),
        ),
    ]
    text = build_kitchen_ticket_text(sale, "مشويات", lines)
    assert "ستيك" in text and "x2" in text
    assert "عصير" in text
    assert "50" not in text
    assert "100" not in text
    assert "إجمالي" not in text
    assert "د.ل" not in text


def test_prebill_receipt_text_omits_prices_and_total(monkeypatch):
    sale = SimpleNamespace(
        id=7,
        created_at=None,
        table=None,
        context_type=SaleContext.TABLE,
        external_order_type=None,
        delivery_zone_name=None,
        delivery_fee=None,
        customer=None,
        total=Decimal("80.000"),
        lines=[],
    )

    class Sec:
        root_title = "مشروبات"
        subgroups = [
            SimpleNamespace(
                title=None,
                lines=[
                    SimpleNamespace(
                        product=SimpleNamespace(name_ar="كابتشينو"),
                        quantity=Decimal("1"),
                        unit_price=Decimal("8"),
                        line_total=Decimal("8"),
                        line_note="",
                    )
                ],
            )
        ]

    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [Sec()],
    )
    text = build_sale_receipt_text(
        MagicMock(),
        sale,
        store_name="اختبار",
        title="أمر تجهيز",
        is_prebill=True,
    )
    assert "كابتشينو" in text
    assert "× 1" in text or "x 1" in text.lower() or "1" in text
    assert "8 د.ل" not in text
    assert "الإجمالي" not in text
    assert "بلا أسعار" in text or "للتنفيذ" in text


def test_final_receipt_text_keeps_prices(monkeypatch):
    sale = SimpleNamespace(
        id=8,
        created_at=None,
        table=None,
        context_type=SaleContext.TABLE,
        external_order_type=None,
        delivery_zone_name=None,
        delivery_fee=None,
        customer=None,
        total=Decimal("8.000"),
        lines=[],
    )

    class Sec:
        root_title = "مشروبات"
        subgroups = [
            SimpleNamespace(
                title=None,
                lines=[
                    SimpleNamespace(
                        product=SimpleNamespace(name_ar="كابتشينو"),
                        quantity=Decimal("1"),
                        unit_price=Decimal("8"),
                        line_total=Decimal("8"),
                        line_note="",
                    )
                ],
            )
        ]

    monkeypatch.setattr(
        "modules.printing.receipt_text.build_receipt_sections",
        lambda db, s: [Sec()],
    )
    text = build_sale_receipt_text(
        MagicMock(),
        sale,
        store_name="اختبار",
        title="فاتورة",
        is_prebill=False,
    )
    assert "كابتشينو" in text
    assert "8" in text
    assert "الإجمالي" in text


def test_enqueue_prep_prints_drinks_and_grill(monkeypatch):
    """مشروبات على طابعة الكاشير + مشويات على طابعة القسم."""
    drinks = SimpleNamespace(
        id=1, name="مشروبات", code="DRINKS", is_active=True, printer_id=None
    )
    grill = SimpleNamespace(
        id=2, name="مشويات", code="GRILL", is_active=True, printer_id=None
    )
    drink_line = SimpleNamespace(
        product=SimpleNamespace(name_ar="عصير", kitchen_section_id=1, category=None),
        quantity=Decimal("1"),
        line_note="",
    )
    grill_line = SimpleNamespace(
        product=SimpleNamespace(name_ar="ستيك", kitchen_section_id=2, category=None),
        quantity=Decimal("2"),
        line_note="",
    )
    sale = SimpleNamespace(id=99, table=None, lines=[drink_line, grill_line])
    created = []

    monkeypatch.setattr(
        "modules.kds.sections_seed.ensure_default_kitchen_sections",
        lambda db: [drinks, grill],
    )
    monkeypatch.setattr(
        printing_service,
        "group_lines_by_kitchen_section",
        lambda db, s: {1: [drink_line], 2: [grill_line]},
    )
    monkeypatch.setattr(
        printing_service,
        "resolve_kitchen_section_printer",
        lambda db, section: SimpleNamespace(id=section.id, name=section.name),
    )
    monkeypatch.setattr(
        printing_service,
        "resolve_drinks_printer",
        lambda db, section=None: SimpleNamespace(id=10, name="cashier"),
    )
    monkeypatch.setattr(
        printing_service,
        "get_prep_printer",
        lambda db: SimpleNamespace(id=9, name="prep"),
    )
    monkeypatch.setattr(
        printing_service,
        "get_receipt_printer",
        lambda db, domain=None: SimpleNamespace(id=10, name="cashier"),
    )

    def fake_create(db, *, printer, job_type, text, kitchen_ticket_id=None, logo_url=None, image_b64=None):
        job = SimpleNamespace(id=len(created) + 1, printer=printer, text=text, job_type=job_type)
        created.append(job)
        return job

    monkeypatch.setattr(printing_service, "create_print_job", fake_create)

    db = MagicMock()
    db.get.side_effect = lambda model, pk: drinks if pk == 1 else grill if pk == 2 else None

    jobs = printing_service.enqueue_prep_section_prints(db, sale)
    assert len(jobs) == 2
    printer_names = {j.printer.name for j in created}
    assert "مشويات" in printer_names
    assert "cashier" in printer_names
    texts = "\n".join(j.text for j in created)
    assert "ستيك" in texts
    assert "عصير" in texts
    assert "د.ل" not in texts


def test_enqueue_prep_drinks_only_prints_one_job(monkeypatch):
    drinks = SimpleNamespace(
        id=1, name="مشروبات", code="DRINKS", is_active=True, printer_id=None
    )
    drink_line = SimpleNamespace(
        product=SimpleNamespace(name_ar="نسكافيه", kitchen_section_id=1, category=None),
        quantity=Decimal("1"),
        line_note="",
    )
    sale = SimpleNamespace(id=100, table=None, lines=[drink_line])
    created = []

    monkeypatch.setattr(
        "modules.kds.sections_seed.ensure_default_kitchen_sections",
        lambda db: [drinks],
    )
    monkeypatch.setattr(
        printing_service,
        "group_lines_by_kitchen_section",
        lambda db, s: {1: [drink_line]},
    )
    monkeypatch.setattr(
        printing_service,
        "resolve_drinks_printer",
        lambda db, section=None: SimpleNamespace(id=9, name="drinks"),
    )

    def fake_create(db, *, printer, job_type, text, kitchen_ticket_id=None, logo_url=None, image_b64=None):
        job = SimpleNamespace(id=1, printer=printer, text=text)
        created.append(job)
        return job

    monkeypatch.setattr(printing_service, "create_print_job", fake_create)

    db = MagicMock()
    db.get.side_effect = lambda model, pk: drinks if pk == 1 else None

    jobs = printing_service.enqueue_prep_section_prints(db, sale)
    assert len(jobs) == 1
    assert created[0].printer.name == "drinks"
    assert "نسكافيه" in created[0].text


def test_enqueue_prep_prints_unsectioned_drinks_on_cashier(monkeypatch):
    """صنف مشروب بلا kitchen_section_id يُطبع على طابعة الكاشير."""
    drink_line = SimpleNamespace(
        product=SimpleNamespace(
            name_ar="كابتشينو", kitchen_section_id=None, category=None
        ),
        quantity=Decimal("1"),
        line_note="",
    )
    sale = SimpleNamespace(id=101, table=None, lines=[drink_line])
    created = []

    monkeypatch.setattr(
        "modules.kds.sections_seed.ensure_default_kitchen_sections",
        lambda db: [],
    )
    monkeypatch.setattr(
        printing_service,
        "group_lines_by_kitchen_section",
        lambda db, s: {},
    )
    monkeypatch.setattr(
        printing_service,
        "resolve_kitchen_section_id",
        lambda db, product: None,
    )
    monkeypatch.setattr(
        printing_service,
        "resolve_drinks_printer",
        lambda db, section=None: SimpleNamespace(id=10, name="cashier"),
    )
    monkeypatch.setattr(
        printing_service,
        "get_prep_printer",
        lambda db: SimpleNamespace(id=9, name="prep"),
    )
    monkeypatch.setattr(
        printing_service,
        "get_receipt_printer",
        lambda db, domain=None: SimpleNamespace(id=10, name="cashier"),
    )

    def fake_create(db, *, printer, job_type, text, kitchen_ticket_id=None, logo_url=None, image_b64=None):
        job = SimpleNamespace(id=1, printer=printer, text=text)
        created.append(job)
        return job

    monkeypatch.setattr(printing_service, "create_print_job", fake_create)

    jobs = printing_service.enqueue_prep_section_prints(MagicMock(), sale)
    assert len(jobs) == 1
    assert created[0].printer.name == "cashier"
    assert "كابتشينو" in created[0].text

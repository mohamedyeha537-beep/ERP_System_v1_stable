"""أصناف السلطات المرتبطة بقسم SALAD المعطّل يجب أن تُوجَّه إلى GRILL."""
from __future__ import annotations

from types import SimpleNamespace

from modules.printing.service import resolve_kitchen_section_id


class _FakeDb:
    def __init__(self, sections: dict[int, object]):
        self._sections = sections

    def get(self, model, pk):
        return self._sections.get(int(pk))


def test_resolve_skips_inactive_salad_and_uses_name_hint(monkeypatch):
    grill = SimpleNamespace(id=1, code="GRILL", is_active=True)
    salad = SimpleNamespace(id=4, code="SALAD", is_active=False)
    db = _FakeDb({1: grill, 4: salad})

    product = SimpleNamespace(
        kitchen_section_id=4,
        kitchen_department_id=None,
        name_ar="سلطة فتوش",
        category=SimpleNamespace(
            name_ar="السلطات",
            kitchen_section_id=4,
            parent_id=None,
            parent=None,
        ),
    )

    monkeypatch.setattr(
        "modules.kds.section_rules.section_id_by_code",
        lambda _db, code: 1 if code == "GRILL" else None,
    )
    assert resolve_kitchen_section_id(db, product) == 1

"""Jinja must keep prepayment_percent=0 (not coerce to 100 via default)."""
from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape


def test_booking_form_preserves_zero_prepayment_percent():
    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    env = Environment(
        loader=FileSystemLoader(str(root)),
        autoescape=select_autoescape(["html"]),
    )
    # لا نرندر الصفحة كاملة (تحتاج سياق ضخم) — نتحقق من تعبير القالب
    src = (root / "hotel" / "booking_form.html").read_text(encoding="utf-8")
    assert "prepayment_percent | default(0, true)" in src
    assert "prepayment_percent | default(100)" not in src

    # default(..., true) يحتفظ بـ 0 ولا يستبدل إلا إن كان المتغير غير معرّف
    good = env.from_string("{{ v | default(0, true) }}")
    assert good.render(v=0) == "0"
    assert good.render() == "0"

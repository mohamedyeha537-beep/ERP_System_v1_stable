"""تنسيق الأرقام: كميات بدون أصفار زائدة، ومبالغ بجزء عشري صغير."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from markupsafe import Markup, escape


def to_decimal(value: Any) -> Decimal:
    try:
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def format_qty_plain(value: Any) -> str:
    """كمية نصية: 2.0000 → 2 ، 2.5 → 2.5"""
    dec = to_decimal(value)
    text = format(dec.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def format_qty_markup(value: Any) -> Markup:
    """كمية HTML — الجزء العشري (إن وُجد) بحجم أصغر."""
    plain = format_qty_plain(value)
    sign = ""
    body = plain
    if body.startswith("-"):
        sign = "-"
        body = body[1:]
    if "." not in body:
        return Markup(escape(sign + body))
    whole, frac = body.split(".", 1)
    return _fraction_markup(sign, whole, frac)


def format_money_plain(value: Any) -> str:
    dec = to_decimal(value).quantize(Decimal("0.001"))
    sign = "-" if dec < 0 else ""
    raw = format(abs(dec), "f")
    whole, frac = raw.split(".")
    return f"{sign}{whole}.{frac}"


def format_money_markup(value: Any) -> Markup:
    """مبلغ HTML — ثلاث خانات عشرية والجزء العشري بحجم أصغر."""
    dec = to_decimal(value).quantize(Decimal("0.001"))
    sign = "-" if dec < 0 else ""
    raw = format(abs(dec), "f")
    whole, frac = raw.split(".")
    return _fraction_markup(sign, whole, frac)


def _fraction_markup(sign: str, whole: str, frac: str) -> Markup:
    """غلاف LTR حتى لا ينعكس الجزء العشري في الفاتورة RTL، مع إبقاء القيمة كما هي."""
    return Markup(
        f'<span class="money-num" dir="ltr">{escape(sign + whole)}'
        f'<span class="num-frac">.{escape(frac)}</span></span>'
    )


def format_money_display_markup(value: Any) -> Markup:
    """نص مبلغ جاهز (مثل 56.000) مع جزء عشري أصغر دون تغيير القيمة."""
    text = str(value if value is not None else "0").strip()
    if not text:
        text = "0"
    sign = ""
    body = text
    if body[:1] in ("-", "−"):
        sign = body[0]
        body = body[1:]
    if "." not in body:
        return Markup(escape(sign + body))
    whole, frac = body.split(".", 1)
    if not frac:
        return Markup(escape(sign + body))
    return _fraction_markup(sign, whole, frac)

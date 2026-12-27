"""فاتورة يوم واحد من الإقامة — طباعة فقط بلا تغيير الفوليو."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from modules.hotel.folio import FolioLine, FolioSummary
from modules.hotel.stay_night_invoice import (
    apply_night_only_folio,
    night_rate_on,
    parse_stay_night,
)


def _booking(**kwargs):
    base = dict(
        check_in=date(2026, 12, 12),
        check_out=date(2026, 12, 16),
        first_chargeable_night=date(2026, 12, 12),
        nightly_rate=Decimal("590.000"),
        stay_rate_slices='[{"nights": 4, "rate": "590.000"}]',
        accommodation_total=Decimal("2360.000"),
        discount_amount=Decimal("0"),
        paid_amount=Decimal("1770.000"),
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _folio(*, acc: str, paid: str, extra: Decimal = Decimal("0")) -> FolioSummary:
    accommodation = Decimal(acc)
    paid_amt = Decimal(paid)
    total = accommodation + extra
    lines = [
        FolioLine(
            kind="accommodation",
            description="إقامة 4 ليلة",
            amount=accommodation,
            folio_side="COMPANY",
        )
    ]
    if extra:
        lines.append(
            FolioLine(kind="pos", description="فاتورة مطعم", amount=extra, folio_side="COMPANY")
        )
    return FolioSummary(
        accommodation=accommodation,
        pos_charges=extra,
        services=Decimal("0"),
        discount=Decimal("0"),
        paid=paid_amt,
        total=total,
        balance=total - paid_amt,
        lines=lines,
    )


def test_parse_stay_night_accepts_iso_date():
    assert parse_stay_night("2026-12-15") == date(2026, 12, 15)
    assert parse_stay_night(" 2026-12-15 ") == date(2026, 12, 15)
    assert parse_stay_night("") is None
    assert parse_stay_night("15/12/2026") is None


def test_extension_night_uses_that_night_rate_only():
    booking = _booking()
    assert night_rate_on(booking, date(2026, 12, 15)) == Decimal("590.000")
    assert night_rate_on(booking, date(2026, 12, 12)) == Decimal("590.000")
    assert night_rate_on(booking, date(2026, 12, 16)) is None
    assert night_rate_on(booking, date(2026, 12, 11)) is None


def test_night_invoice_hides_other_nights_and_restaurant():
    booking = _booking(paid_amount=Decimal("1470.000"), nightly_rate=Decimal("490.000"))
    booking.stay_rate_slices = '[{"nights": 4, "rate": "490.000"}]'
    booking.accommodation_total = Decimal("1960.000")
    folio = _folio(acc="1960.000", paid="1470.000", extra=Decimal("21.000"))

    night_folio = apply_night_only_folio(folio, booking, date(2026, 12, 15))

    assert night_folio.accommodation == Decimal("490.000")
    assert night_folio.pos_charges == Decimal("0")
    assert night_folio.total == Decimal("490.000")
    assert night_folio.paid == Decimal("0")
    assert night_folio.balance == Decimal("490.000")
    assert len(night_folio.lines) == 1
    assert night_folio.lines[0].kind == "accommodation"
    assert "2026-12-15" in night_folio.lines[0].description
    assert "ليلة" in night_folio.lines[0].description
    # الفوليو الأصلي لا يتغيّر
    assert folio.total == Decimal("1981.000")
    assert folio.accommodation == Decimal("1960.000")


def test_prepaid_nights_do_not_mark_extension_day_as_paid():
    booking = _booking()
    folio = _folio(acc="2360.000", paid="1770.000")
    night_folio = apply_night_only_folio(folio, booking, date(2026, 12, 15))
    assert night_folio.total == Decimal("590.000")
    assert night_folio.paid == Decimal("0")
    assert night_folio.balance == Decimal("590.000")


def test_first_night_invoice_shows_payment_already_applied():
    booking = _booking()
    folio = _folio(acc="2360.000", paid="1770.000")
    night_folio = apply_night_only_folio(folio, booking, date(2026, 12, 12))
    assert night_folio.total == Decimal("590.000")
    assert night_folio.paid == Decimal("590.000")
    assert night_folio.balance == Decimal("0")


def test_mixed_rate_slices_charge_the_night_own_rate():
    booking = _booking(
        stay_rate_slices='[{"nights": 3, "rate": "590.000"}, {"nights": 1, "rate": "640.000"}]',
        accommodation_total=Decimal("2410.000"),
    )
    assert night_rate_on(booking, date(2026, 12, 14)) == Decimal("590.000")
    assert night_rate_on(booking, date(2026, 12, 15)) == Decimal("640.000")

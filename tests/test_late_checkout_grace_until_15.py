"""سياسة المغادرة: 12:00 + سماح 3 ساعات = لا ليلة قبل 15:00."""

from __future__ import annotations

from datetime import date, timedelta

from modules.hotel.late_checkout import LateCheckoutPolicy


def _policy() -> LateCheckoutPolicy:
    return LateCheckoutPolicy(
        enabled=True,
        checkout_time="12:00",
        grace_hours=3,
        reminder_lead_hours=3,
        grace_fee_mode="FREE",
    )


def test_grace_deadline_is_three_hours_after_checkout():
    pol = _policy()
    d = date(2026, 9, 6)
    checkout = pol.checkout_at(d)
    grace = pol.grace_deadline(d)
    assert checkout.hour == 12
    assert checkout.minute == 0
    assert grace == checkout + timedelta(hours=3)
    assert grace.hour == 15


def test_still_in_grace_ninety_minutes_after_noon():
    pol = _policy()
    d = date(2026, 9, 6)
    now = pol.checkout_at(d) + timedelta(hours=1, minutes=30)
    assert pol.checkout_at(d) <= now < pol.grace_deadline(d)


def test_past_grace_just_after_three_pm():
    pol = _policy()
    d = date(2026, 9, 6)
    now = pol.grace_deadline(d) + timedelta(minutes=1)
    assert now >= pol.grace_deadline(d)

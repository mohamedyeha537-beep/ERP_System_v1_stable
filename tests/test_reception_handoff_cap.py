"""اعتماد الخزينة لا يسحب مال الجلسات الأحدث."""
from decimal import Decimal

import pytest

from modules.hotel.shift_handoff import HotelShiftHandoffError, cap_reception_handoff


def test_full_claim_moves_when_later_sessions_stay_covered():
    cash, bank, note = cap_reception_handoff(
        requested_cash=Decimal("0"),
        requested_bank=Decimal("5490"),
        wallet_cash=Decimal("1000"),
        wallet_bank=Decimal("23727"),
        newer_cash=Decimal("13567"),
        newer_bank=Decimal("6390"),
        collected_cash=Decimal("0"),
        collected_bank=Decimal("5490"),
    )
    assert cash == Decimal("0.000")
    assert bank == Decimal("5490.000")
    assert note == ""


def test_overdraw_of_later_bank_is_refused_when_this_session_did_not_collect_it():
    with pytest.raises(HotelShiftHandoffError, match="جلسات أحدث"):
        cap_reception_handoff(
            requested_cash=Decimal("0"),
            requested_bank=Decimal("3160"),
            wallet_cash=Decimal("0"),
            wallet_bank=Decimal("8390"),
            newer_cash=Decimal("0"),
            newer_bank=Decimal("6390"),
            collected_cash=Decimal("0"),
            collected_bank=Decimal("1000"),
        )


def test_money_already_taken_by_an_older_approval_is_not_transferred_again():
    cash, bank, note = cap_reception_handoff(
        requested_cash=Decimal("340"),
        requested_bank=Decimal("2560"),
        wallet_cash=Decimal("13077"),
        wallet_bank=Decimal("20"),
        newer_cash=Decimal("13227"),
        newer_bank=Decimal("3830"),
        collected_cash=Decimal("340"),
        collected_bank=Decimal("2560"),
    )
    assert cash == Decimal("0.000")
    assert bank == Decimal("0.000")
    assert "سبق إلى الخزينة" in note
    assert "لا يُخصم من الموظف" in note


def test_only_the_unreserved_remainder_moves():
    cash, bank, note = cap_reception_handoff(
        requested_cash=Decimal("11010"),
        requested_bank=Decimal("590"),
        wallet_cash=Decimal("13077"),
        wallet_bank=Decimal("20"),
        newer_cash=Decimal("2217"),
        newer_bank=Decimal("3240"),
        collected_cash=Decimal("11010"),
        collected_bank=Decimal("590"),
    )
    assert cash == Decimal("10860.000")
    assert bank == Decimal("0.000")
    assert "سبق إلى الخزينة كاش 150.000" in note


def test_wallet_topup_counts_as_collected_for_partial_attributable_cash():
    """جلسة 342: متوقع 1850 (مدفوعات+شحن) لكن الجلسات الأحدث تحجز جزءاً من الرصيد."""
    cash, bank, note = cap_reception_handoff(
        requested_cash=Decimal("1850"),
        requested_bank=Decimal("0"),
        wallet_cash=Decimal("3936.998"),
        wallet_bank=Decimal("2141"),
        newer_cash=Decimal("2170"),
        newer_bank=Decimal("2141"),
        collected_cash=Decimal("1850"),  # بعد احتساب شحن المحفظة
        collected_bank=Decimal("0"),
    )
    assert cash == Decimal("1766.998")
    assert bank == Decimal("0.000")
    assert "سبق إلى الخزينة كاش 83.002" in note
    assert "لا يُخصم من الموظف" in note


def test_without_collected_proof_same_shortfall_is_refused():
    with pytest.raises(HotelShiftHandoffError, match="جلسات أحدث"):
        cap_reception_handoff(
            requested_cash=Decimal("1850"),
            requested_bank=Decimal("0"),
            wallet_cash=Decimal("3936.998"),
            wallet_bank=Decimal("2141"),
            newer_cash=Decimal("2170"),
            newer_bank=Decimal("2141"),
            collected_cash=Decimal("390"),  # مدفوعات فقط دون شحن المحفظة
            collected_bank=Decimal("0"),
        )

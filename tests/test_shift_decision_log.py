"""نص سجل القرار يشرح سبب الفرق حتى تُراجع الجلسة من اللوج."""

from decimal import Decimal

from modules.session_activity.decision_log import (
    close_count_summary,
    forgive_failure_summary,
    handoff_result_summary,
)


def test_close_summary_names_cash_shortage_against_receipts():
    text = close_count_summary(
        shift_id=27,
        expected_cash=Decimal("1455"),
        expected_bank=Decimal("0"),
        counted_cash=Decimal("410"),
        counted_bank=Decimal("0"),
        accept_counted=False,
    )
    assert "جلسة فندق #27" in text
    assert "عجز كاش 1045" in text
    assert "إيصالات الجلسة" in text
    assert "لا يُخصم من الراتب" in text


def test_close_summary_says_counted_was_accepted():
    text = close_count_summary(
        shift_id=33,
        expected_cash=Decimal("3200"),
        expected_bank=Decimal("6890"),
        counted_cash=Decimal("0"),
        counted_bank=Decimal("0"),
        accept_counted=True,
    )
    assert "اعتُمد المعدود" in text
    assert "3200" in text
    assert "6890" in text


def test_handoff_summary_explains_wallet_shortfall():
    text = handoff_result_summary(
        shift_id=38,
        cashier_cash=Decimal("4476"),
        cashier_bank=Decimal("141745"),
        asked_cash=Decimal("1866"),
        asked_bank=Decimal("134855"),
        transferred_cash=Decimal("1866"),
        transferred_bank=Decimal("134855"),
        wallet_cash=Decimal("1866"),
        wallet_bank=Decimal("134855"),
        note="",
    )
    assert "عجز كاش 2610" in text
    assert "عجز مصرف 6890" in text
    assert "رصيد المحفظة" in text
    assert "لم يُخصم من الراتب" in text


def test_handoff_summary_explains_swap_from_bank_to_cash():
    text = handoff_result_summary(
        shift_id=173,
        cashier_cash=Decimal("0"),
        cashier_bank=Decimal("780"),
        asked_cash=Decimal("0"),
        asked_bank=Decimal("780"),
        transferred_cash=Decimal("780"),
        transferred_bank=Decimal("0"),
        wallet_cash=Decimal("5000"),
        wallet_bank=Decimal("100"),
        note="",
    )
    assert "من محفظة الكاش" in text
    assert "780" in text


def test_forgive_failure_says_why_and_that_owner_is_absent():
    text = forgive_failure_summary(
        shift_id=1234,
        amount=Decimal("5"),
        kind_ar="كاش",
        wallet_name="استقبال الفندق — كاش",
        wallet_balance=Decimal("0"),
        error="رصيد «استقبال الفندق — كاش» (0.000 د.ل) لا يكفي للمبلغ (5.000 د.ل). اختر خزينة برصيد كافٍ، أو حساب المالك إن لزم.",
    )
    assert "رُفض عفو" in text
    assert "0" in text
    assert "حساب المالك لا يظهر" in text

"""حماية إقفال جلسة الفندق من المتوقع السالب والإدخال الخاطئ."""

from __future__ import annotations

from decimal import Decimal

import pytest

from modules.hotel.shift_close_rows import validate_hotel_shift_close_counts


def test_rejects_negative_counted():
    with pytest.raises(ValueError, match="سالباً"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("100"),
            expected_bank=Decimal("0"),
            counted_cash=Decimal("-1"),
            counted_bank=Decimal("0"),
        )


def test_rejects_negative_expected():
    with pytest.raises(ValueError, match="سالب"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("-5538"),
            expected_bank=Decimal("10800"),
            counted_cash=Decimal("0"),
            counted_bank=Decimal("10800"),
        )


def test_rejects_mirror_of_negative_expected():
    """إدخال |المتوقع| عند المتوقع السالب → فائض وهمي 2×."""
    with pytest.raises(ValueError, match="مطلق|القيمة المطلقة"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("-5538"),
            expected_bank=Decimal("10800"),
            counted_cash=Decimal("5538"),
            counted_bank=Decimal("10800"),
        )


def test_rejects_bank_amount_typed_into_cash():
    with pytest.raises(ValueError, match="كاش"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("0"),
            expected_bank=Decimal("10800"),
            counted_cash=Decimal("5538"),
            counted_bank=Decimal("10800"),
        )


def test_accepts_balanced_close():
    validate_hotel_shift_close_counts(
        expected_cash=Decimal("0"),
        expected_bank=Decimal("10800"),
        counted_cash=Decimal("0"),
        counted_bank=Decimal("10800"),
    )


def test_accepts_small_variance():
    validate_hotel_shift_close_counts(
        expected_cash=Decimal("1000"),
        expected_bank=Decimal("500"),
        counted_cash=Decimal("995"),
        counted_bank=Decimal("500"),
    )


def test_rejects_absurd_variance():
    with pytest.raises(ValueError, match="أكبر من المسموح"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("100"),
            expected_bank=Decimal("0"),
            counted_cash=Decimal("9000"),
            counted_bank=Decimal("0"),
        )


def test_rejects_huge_bank_count_when_expected_near_zero():
    """مثل جلسة #82: معدود مصرف 16590 بينما المتوقع ≈ 0."""
    with pytest.raises(ValueError, match="المصرف"):
        validate_hotel_shift_close_counts(
            expected_cash=Decimal("1997"),
            expected_bank=Decimal("0"),
            counted_cash=Decimal("1997"),
            counted_bank=Decimal("16590"),
        )


def test_admin_override_still_blocks_catastrophic_diff():
    # الاعتماد يتجاوز حد النسبة؛ يُستخدم لتصحيح كوارث بعد المسودة فقط
    validate_hotel_shift_close_counts(
        expected_cash=Decimal("23991"),
        expected_bank=Decimal("0"),
        counted_cash=Decimal("40"),
        counted_bank=Decimal("0"),
        allow_large_diff=True,
    )


def test_allow_large_diff_within_admin_cap():
    validate_hotel_shift_close_counts(
        expected_cash=Decimal("5000"),
        expected_bank=Decimal("0"),
        counted_cash=Decimal("4800"),
        counted_bank=Decimal("0"),
        allow_large_diff=True,
    )

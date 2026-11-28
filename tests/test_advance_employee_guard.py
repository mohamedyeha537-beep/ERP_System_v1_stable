"""رفض سلفة مكتوبة بالاسم إذا لم يكن الموظف مسجّلاً."""
import pytest

from modules.hr.advance_guard import (
    AMBIGUOUS_EMPLOYEE_ADVANCE,
    AdvanceNameAmbiguous,
    looks_like_employee_advance,
    match_advance_employee,
)

STAFF = [
    (1, "أحمد علي"),
    (2, "خليل رأفت خليل"),
    (3, "علي حسن"),
]


def test_note_with_unknown_employee_is_an_advance_without_a_match():
    note = "سلفة موظف شخص غير موجود"
    assert looks_like_employee_advance("أخرى", "", note) is True
    assert match_advance_employee(STAFF, "", note) is None


def test_exact_registered_name_matches_one_employee():
    assert match_advance_employee(STAFF, "خليل رأفت خليل", "سلفة") == 2


def test_full_name_inside_the_note_matches():
    assert match_advance_employee(STAFF, "", "تم التسليم الى أحمد علي") == 1


def test_partial_name_does_not_match_a_longer_employee():
    assert match_advance_employee(STAFF, "", "سلفة موظف خليل") is None


def test_two_full_names_in_one_note_are_ambiguous():
    with pytest.raises(AdvanceNameAmbiguous, match=AMBIGUOUS_EMPLOYEE_ADVANCE):
        match_advance_employee(STAFF, "", "سلفة أحمد علي وخليل رأفت خليل")


def test_ordinary_expense_is_not_an_advance():
    assert looks_like_employee_advance("تشغيل", "", "توصيل بطاطا") is False


def test_salary_payment_is_not_treated_as_a_new_advance():
    assert looks_like_employee_advance("رواتب", "أحمد علي", "بعد خصم السلف") is False


def test_advance_category_still_counts_even_without_a_note():
    assert looks_like_employee_advance("سلف موظفين", "اسم غلط", "") is True


def test_longer_registered_name_wins_over_a_shorter_one_inside_it():
    staff = STAFF + [(4, "علي")]
    assert match_advance_employee(staff, "", "سلفة علي حسن") == 3
    assert match_advance_employee(staff, "", "سلفة علي") == 4

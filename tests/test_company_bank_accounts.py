"""حسابات تحويل الشركات لعروض السعر."""
from __future__ import annotations

from modules.hotel.company_bank_accounts import (
    CompanyBankAccount,
    list_company_bank_accounts,
    save_company_bank_accounts,
)


def test_save_and_list_company_bank_accounts():
    store: dict[str, str] = {}
    import modules.hotel.company_bank_accounts as mod

    original_get = mod.get_setting
    original_set = mod.set_setting

    def _get(_db, key, default=""):
        return store.get(key, default)

    def _set(_db, key, value):
        store[key] = value

    mod.get_setting = _get  # type: ignore[assignment]
    mod.set_setting = _set  # type: ignore[assignment]
    try:
        db = object()
        assert list_company_bank_accounts(db) == []
        saved = save_company_bank_accounts(
            db,
            [
                {"bank_name": "مصرف الجمهورية", "account_number": "123456"},
                {"bank_name": "  ", "account_number": "999"},
                {"bank_name": "تجاهل", "account_number": ""},
            ],
        )
        assert len(saved) == 2
        assert saved[0] == CompanyBankAccount("مصرف الجمهورية", "123456")
        assert saved[1].bank_name == "مصرف"
        assert saved[1].account_number == "999"
        assert list_company_bank_accounts(db) == saved
    finally:
        mod.get_setting = original_get  # type: ignore[assignment]
        mod.set_setting = original_set  # type: ignore[assignment]

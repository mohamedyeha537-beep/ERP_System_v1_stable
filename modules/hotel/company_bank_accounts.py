"""حسابات تحويل الشركات — اسم المصرف ورقم الحساب، قابلة للتعديل من إعدادات الحجز."""
from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from modules.settings.service import get_setting, set_setting

SETTING_KEY = "hotel_company_bank_accounts_json"


@dataclass(frozen=True)
class CompanyBankAccount:
    bank_name: str
    account_number: str


def _normalize_row(raw: dict | None) -> CompanyBankAccount | None:
    if not isinstance(raw, dict):
        return None
    bank = str(raw.get("bank_name") or raw.get("bank") or "").strip()
    account = str(raw.get("account_number") or raw.get("account") or "").strip()
    if not bank and not account:
        return None
    if not bank:
        bank = "مصرف"
    if not account:
        return None
    return CompanyBankAccount(bank_name=bank[:120], account_number=account[:120])


def list_company_bank_accounts(db: Session) -> list[CompanyBankAccount]:
    raw = (get_setting(db, SETTING_KEY, "[]") or "[]").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[CompanyBankAccount] = []
    for item in data:
        row = _normalize_row(item if isinstance(item, dict) else None)
        if row is not None:
            out.append(row)
    return out


def save_company_bank_accounts(
    db: Session, rows: list[dict] | list[CompanyBankAccount]
) -> list[CompanyBankAccount]:
    cleaned: list[dict] = []
    for item in rows:
        if isinstance(item, CompanyBankAccount):
            row = item
        else:
            row = _normalize_row(item if isinstance(item, dict) else None)
        if row is None:
            continue
        cleaned.append(
            {"bank_name": row.bank_name, "account_number": row.account_number}
        )
    set_setting(db, SETTING_KEY, json.dumps(cleaned, ensure_ascii=False))
    return [
        CompanyBankAccount(
            bank_name=r["bank_name"], account_number=r["account_number"]
        )
        for r in cleaned
    ]

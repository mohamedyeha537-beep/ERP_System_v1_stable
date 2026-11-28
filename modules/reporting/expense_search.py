"""بحث مصروفات التقرير بكلمة في الجهة والملاحظة والتصنيف والمحفظة."""
from __future__ import annotations

from decimal import Decimal


def normalize_expense_query(raw: str | None, *, limit: int = 80) -> str:
    text = " ".join((raw or "").split())
    return text[:limit]


def expense_search_text(item, wallet_label: str = "") -> str:
    chunks = [
        getattr(item, "supplier", None),
        getattr(item, "note", None),
        getattr(item, "expense_category", None),
        getattr(item, "supplier_invoice_ref", None),
        wallet_label,
        getattr(item, "id", None),
    ]
    return " ".join(str(part).strip() for part in chunks if part and str(part).strip())


def filter_expenses(items, query: str | None, label_of):
    needle = normalize_expense_query(query).casefold()
    if not needle:
        return list(items)
    matched = []
    for item in items:
        wallet = ""
        try:
            wallet = label_of(item) or ""
        except Exception:  # noqa: BLE001
            wallet = ""
        if needle in expense_search_text(item, wallet).casefold():
            matched.append(item)
    return matched


def expense_rollups(items, label_of):
    """(count, total, by_category, by_wallet) من نفس الصفوف المعروضة."""
    total = Decimal("0")
    by_cat: dict[str, list] = {}
    by_wallet: dict[str, list] = {}
    for item in items:
        amount = Decimal(str(getattr(item, "amount", 0) or 0))
        total += amount
        category = (getattr(item, "expense_category", None) or "").strip() or "غير مصنّف"
        _add_bucket(by_cat, category, amount)
        wallet = ""
        try:
            wallet = (label_of(item) or "").strip()
        except Exception:  # noqa: BLE001
            wallet = ""
        _add_bucket(by_wallet, wallet or "—", amount)
    return (
        len(items),
        total,
        _sorted_buckets(by_cat),
        _sorted_buckets(by_wallet),
    )


def _add_bucket(buckets: dict[str, list], key: str, amount: Decimal) -> None:
    row = buckets.get(key)
    if row is None:
        buckets[key] = [1, amount]
        return
    row[0] += 1
    row[1] += amount


def _sorted_buckets(buckets: dict[str, list]) -> list[tuple[str, int, Decimal]]:
    rows = [(name, int(count), amount) for name, (count, amount) in buckets.items()]
    return sorted(rows, key=lambda row: row[2], reverse=True)

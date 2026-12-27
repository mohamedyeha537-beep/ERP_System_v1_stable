"""تجميع الموردين من فواتير الشراء (بدون جدول رئيسي)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from modules.payments.cost_reference import COST_REFERENCE_SUPPLIER, is_cost_reference_purchase
from modules.payments.models import PurchaseKind
from modules.payables.service import _load_purchases_with_paid


def normalize_supplier_name(raw: str | None) -> str:
    return (raw or "").strip()


@dataclass(frozen=True)
class SupplierRow:
    name: str
    last_phone: str | None
    invoice_count: int
    total_purchases: Decimal
    total_paid: Decimal
    outstanding: Decimal
    last_purchase_at: datetime | None


@dataclass(frozen=True)
class SuppliersSummary:
    supplier_count: int
    with_debt_count: int
    total_outstanding: Decimal


@dataclass
class _Bucket:
    name: str
    invoice_count: int = 0
    total_purchases: Decimal = Decimal("0")
    total_paid: Decimal = Decimal("0")
    outstanding: Decimal = Decimal("0")
    last_purchase_at: datetime | None = None
    last_phone: str | None = None
    last_phone_at: datetime | None = None


def list_suppliers(
    db: Session,
    *,
    q: str | None = None,
    kind: PurchaseKind | None = PurchaseKind.INVENTORY,
    domain=None,
    balance_only: bool = False,
    sort: str = "outstanding",
) -> list[SupplierRow]:
    buckets: dict[str, _Bucket] = {}
    for purchase, paid_raw in _load_purchases_with_paid(db, kind=kind, domain=domain):
        if is_cost_reference_purchase(purchase):
            continue
        name = normalize_supplier_name(purchase.supplier)
        if not name or name == COST_REFERENCE_SUPPLIER:
            continue

        total = Decimal(str(purchase.amount or 0)).quantize(Decimal("0.001"))
        paid = Decimal(str(paid_raw or 0)).quantize(Decimal("0.001"))
        outstanding = (total - paid).quantize(Decimal("0.001"))
        if outstanding < 0:
            outstanding = Decimal("0")

        b = buckets.get(name)
        if b is None:
            b = _Bucket(name=name)
            buckets[name] = b
        b.invoice_count += 1
        b.total_purchases += total
        # لا نسمح لدفعة زائدة على فاتورة واحدة بتضخيم إجمالي المدفوع المعروض
        b.total_paid += min(paid, total)
        b.outstanding += outstanding

        created = purchase.created_at
        if created is not None and (
            b.last_purchase_at is None or created > b.last_purchase_at
        ):
            b.last_purchase_at = created

        phone = (purchase.supplier_phone or "").strip() or None
        if phone and created is not None and (
            b.last_phone_at is None or created >= b.last_phone_at
        ):
            b.last_phone = phone
            b.last_phone_at = created
        elif phone and b.last_phone is None:
            b.last_phone = phone

    needle = (q or "").strip().lower()
    rows: list[SupplierRow] = []
    for b in buckets.values():
        if balance_only and b.outstanding <= 0:
            continue
        if needle:
            phone_l = (b.last_phone or "").lower()
            if needle not in b.name.lower() and needle not in phone_l:
                continue
        rows.append(
            SupplierRow(
                name=b.name,
                last_phone=b.last_phone,
                invoice_count=b.invoice_count,
                total_purchases=b.total_purchases.quantize(Decimal("0.001")),
                total_paid=b.total_paid.quantize(Decimal("0.001")),
                outstanding=b.outstanding.quantize(Decimal("0.001")),
                last_purchase_at=b.last_purchase_at,
            )
        )

    sort_key = (sort or "outstanding").lower()
    if sort_key == "name":
        rows.sort(key=lambda r: r.name)
    elif sort_key == "last":
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

        def _last_key(r: SupplierRow) -> datetime:
            at = r.last_purchase_at
            if at is None:
                return epoch
            if at.tzinfo is None:
                return at.replace(tzinfo=timezone.utc)
            return at

        rows.sort(key=_last_key, reverse=True)
    else:
        rows.sort(key=lambda r: (r.outstanding, r.name), reverse=True)
    return rows


def suppliers_summary(rows: list[SupplierRow]) -> SuppliersSummary:
    total = sum((r.outstanding for r in rows), Decimal("0")).quantize(Decimal("0.001"))
    with_debt = sum(1 for r in rows if r.outstanding > 0)
    return SuppliersSummary(
        supplier_count=len(rows),
        with_debt_count=with_debt,
        total_outstanding=total,
    )

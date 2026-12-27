"""كم يمكن تكوين من كل منتج نهائي + نواقص المكوّنات قبل النفاد."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.catalog.bom_explosion import expand_bom_requirements, product_has_recipe
from modules.catalog.models import BillOfMaterialsLine, Product, ProductKind
from modules.inventory.service import get_balance, is_low_stock

LOG = logging.getLogger("inventory.buildable")
Q4 = Decimal("0.0001")
ZERO = Decimal("0")


@dataclass(frozen=True)
class ComponentBuildStatus:
    product_id: int
    name_ar: str
    unit: str
    balance: Decimal
    need_per_unit: Decimal
    reorder_level: Decimal
    can_make: Decimal
    is_low: bool
    is_out: bool
    is_limiting: bool


@dataclass(frozen=True)
class FinalBuildableReport:
    product_id: int
    name_ar: str
    max_buildable: Decimal
    limiting_component_id: int | None
    limiting_name: str | None
    components: list[ComponentBuildStatus]
    has_shortage: bool


def _floor_units(balance: Decimal, need: Decimal) -> Decimal:
    if need <= 0:
        return Decimal("0")
    raw = (Decimal(str(balance)) / Decimal(str(need))).quantize(
        Q4, rounding=ROUND_FLOOR
    )
    if raw < 0:
        return Decimal("0")
    # وحدات كاملة فقط للعرض التشغيلي
    return Decimal(int(raw))


def analyze_final_buildable(
    db: Session,
    product_id: int,
    *,
    warehouse_id: int,
    balances: dict[int, Decimal] | None = None,
    products_by_id: dict[int, Product] | None = None,
) -> FinalBuildableReport | None:
    """يحسب أقصى وحدات يمكن تكوينها والمكوّنات التي تحدّ الإنتاج أو قاربت النفاد."""
    if not product_has_recipe(db, product_id):
        return None
    product = (products_by_id or {}).get(product_id) or db.get(Product, product_id)
    if product is None or not product.is_active:
        return None
    kind = getattr(product.kind, "value", product.kind)
    if str(kind) not in (
        ProductKind.FINAL_SELLABLE.value,
        "FINAL_SELLABLE",
        ProductKind.STOCK_ONLY.value,
        "STOCK_ONLY",
    ):
        return None

    needs = expand_bom_requirements(
        db, product_id, Decimal("1"), include_packaging=False
    )
    if not needs:
        return None

    comps: list[ComponentBuildStatus] = []
    max_buildable: Decimal | None = None
    limiting_id: int | None = None
    limiting_name: str | None = None

    for cid, need in sorted(needs.items(), key=lambda x: x[0]):
        need_q = Decimal(str(need or 0)).quantize(Q4)
        if need_q <= 0:
            continue
        cid_i = int(cid)
        if balances is not None:
            bal = Decimal(str(balances.get(cid_i, ZERO) or 0))
        else:
            bal = Decimal(str(get_balance(db, cid_i, warehouse_id) or 0))
        comp = (products_by_id or {}).get(cid_i) or db.get(Product, cid_i)
        name = (comp.name_ar if comp is not None else f"#{cid_i}") or f"#{cid_i}"
        unit = (comp.unit if comp is not None else "") or ""
        reorder = Decimal(
            str(getattr(comp, "reorder_level", 0) if comp is not None else 0) or 0
        )
        can_make = _floor_units(bal, need_q)
        low = is_low_stock(bal, reorder)
        out = bal < need_q  # لا يكفي لوحدة واحدة
        comps.append(
            ComponentBuildStatus(
                product_id=cid_i,
                name_ar=name,
                unit=unit,
                balance=bal,
                need_per_unit=need_q,
                reorder_level=reorder,
                can_make=can_make,
                is_low=low,
                is_out=out,
                is_limiting=False,
            )
        )
        if max_buildable is None or can_make < max_buildable:
            max_buildable = can_make
            limiting_id = cid_i
            limiting_name = name

    if not comps or max_buildable is None:
        return None

    marked: list[ComponentBuildStatus] = []
    for c in comps:
        marked.append(
            ComponentBuildStatus(
                product_id=c.product_id,
                name_ar=c.name_ar,
                unit=c.unit,
                balance=c.balance,
                need_per_unit=c.need_per_unit,
                reorder_level=c.reorder_level,
                can_make=c.can_make,
                is_low=c.is_low,
                is_out=c.is_out,
                is_limiting=(c.product_id == limiting_id),
            )
        )
    # رتّب: النواقص أولاً ثم المحدِّد
    marked.sort(
        key=lambda c: (
            0 if c.is_out else 1 if c.is_low else 2,
            0 if c.is_limiting else 1,
            c.name_ar,
        )
    )
    has_shortage = any(c.is_low or c.is_out for c in marked) or max_buildable <= 0
    return FinalBuildableReport(
        product_id=int(product_id),
        name_ar=product.name_ar or f"#{product_id}",
        max_buildable=max_buildable,
        limiting_component_id=limiting_id,
        limiting_name=limiting_name,
        components=marked,
        has_shortage=has_shortage,
    )


def list_final_buildable_reports(
    db: Session, *, warehouse_id: int
) -> list[FinalBuildableReport]:
    """كل المنتجات النهائية النشطة التي لها وصفة (بأرصدة مجمّعة لتقليل الاستعلامات)."""
    from modules.inventory.service import _movement_sums_for_warehouse

    finals = list(
        db.scalars(
            select(Product)
            .where(
                Product.is_active.is_(True),
                Product.kind == ProductKind.FINAL_SELLABLE,
            )
            .order_by(Product.name_ar)
        ).all()
    )
    if not finals:
        return []

    parent_ids = [int(p.id) for p in finals]
    # مكوّنات مباشرة في الوصفات (+ منتجات نهائية نفسها للبحث)
    component_ids = set(
        int(x)
        for x in db.scalars(
            select(BillOfMaterialsLine.component_product_id).where(
                BillOfMaterialsLine.parent_product_id.in_(parent_ids)
            )
        ).all()
    )
    # منتجات وسيطة قد تظهر في التفجير — حمّل كل المخزني النشط خفيفًا إن لزم
    stock_ids = set(
        int(x)
        for x in db.scalars(
            select(Product.id).where(
                Product.is_active.is_(True),
                Product.kind == ProductKind.STOCK_ONLY,
            )
        ).all()
    )
    load_ids = component_ids | stock_ids | set(parent_ids)
    products_by_id = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(load_ids))).all()
    }
    balances = _movement_sums_for_warehouse(db, int(warehouse_id))

    out: list[FinalBuildableReport] = []
    for p in finals:
        report = analyze_final_buildable(
            db,
            int(p.id),
            warehouse_id=warehouse_id,
            balances=balances,
            products_by_id=products_by_id,
        )
        if report is not None:
            out.append(report)
    return out


def final_shortage_reports(
    db: Session, *, warehouse_id: int
) -> list[FinalBuildableReport]:
    """منتجات نهائية فيها مكوّن منخفض/نافد أو لا يمكن تكوين أي وحدة."""
    rows = [
        r
        for r in list_final_buildable_reports(db, warehouse_id=warehouse_id)
        if r.has_shortage
    ]
    rows.sort(key=lambda r: (r.max_buildable, r.name_ar))
    return rows


def affected_finals_by_component(
    reports: list[FinalBuildableReport],
) -> dict[int, list[str]]:
    """مكوّن → أسماء المنتجات النهائية المتأثرة (من تقارير النواقص)."""
    mapping: dict[int, list[str]] = {}
    for report in reports:
        for comp in report.components:
            if not (comp.is_low or comp.is_out):
                continue
            mapping.setdefault(comp.product_id, [])
            if report.name_ar not in mapping[comp.product_id]:
                mapping[comp.product_id].append(report.name_ar)
    return mapping


def format_shortage_digest(reports: list[FinalBuildableReport], *, limit: int = 8) -> str:
    """سطر مختصر لرسائل واتساب."""
    if not reports:
        return ""
    bits: list[str] = []
    for r in reports[:limit]:
        short_comps = [
            c.name_ar for c in r.components if c.is_out or c.is_low
        ][:3]
        comps_txt = "، ".join(short_comps) if short_comps else (r.limiting_name or "—")
        bits.append(
            f"{r.name_ar}: يكفي لـ {int(r.max_buildable)} وحدة — نواقص: {comps_txt}"
        )
    extra = len(reports) - limit
    text = "\n".join(f"• {b}" for b in bits)
    if extra > 0:
        text += f"\n• … و{extra} منتج نهائي آخر"
    return text

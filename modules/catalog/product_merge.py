"""دمج أصناف مكررة في صنف واحد مع نقل المراجع وجمع أرصدة المخزون."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from modules.catalog.models import BillOfMaterialsLine, Product
from modules.catalog.service import CatalogError


def _norm_unit(u: str | None) -> str:
    return (u or "").strip().casefold()


def preview_merge_totals(
    db: Session, product_ids: list[int]
) -> tuple[list[Product], dict[int, Decimal], Decimal]:
    """يرجع الأصناف وأرصدتها (كل المخازن) والمجموع."""
    from modules.inventory.models import StockBalance

    ids = list(dict.fromkeys(int(x) for x in product_ids))
    products = list(
        db.scalars(select(Product).where(Product.id.in_(ids)).order_by(Product.id)).all()
    )
    if len(products) != len(ids):
        raise CatalogError("أحد الأصناف المحددة غير موجود.")
    bal_rows = db.execute(
        select(StockBalance.product_id, func.coalesce(func.sum(StockBalance.quantity), 0))
        .where(StockBalance.product_id.in_(ids))
        .group_by(StockBalance.product_id)
    ).all()
    by_id = {int(pid): Decimal(str(qty or 0)) for pid, qty in bal_rows}
    totals = {int(p.id): by_id.get(int(p.id), Decimal("0")).quantize(Decimal("0.0001")) for p in products}
    grand = sum(totals.values(), Decimal("0")).quantize(Decimal("0.0001"))
    return products, totals, grand


def merge_products(
    db: Session,
    *,
    product_ids: list[int],
    keep_product_id: int,
    new_name: str | None = None,
) -> Product:
    """يدمج أصنافاً في ``keep_product_id`` ثم يحذف الباقي.

    - نفس الوحدة مطلوبة.
    - يُجمَع رصيد المخزون عبر نقل الحركات وإعادة احتساب الأرصدة.
    - تُعاد كتابة مراجع الشراء/البيع/التركيبة/الدفعات… إلى الصنف المُبقى.
    """
    ids = list(dict.fromkeys(int(x) for x in product_ids))
    if len(ids) < 2:
        raise CatalogError("اختر صنفين على الأقل للدمج.")
    keep_id = int(keep_product_id)
    if keep_id not in ids:
        raise CatalogError("الصنف المُبقى يجب أن يكون ضمن المحدّدين.")

    products = list(
        db.scalars(select(Product).where(Product.id.in_(ids)).order_by(Product.id)).all()
    )
    if len(products) != len(ids):
        raise CatalogError("أحد الأصناف المحددة غير موجود.")
    by_id = {int(p.id): p for p in products}
    keep = by_id[keep_id]
    sources = [by_id[i] for i in ids if i != keep_id]

    unit0 = _norm_unit(keep.unit)
    for p in sources:
        if _norm_unit(p.unit) != unit0:
            raise CatalogError(
                f"لا يمكن الدمج: الوحدات مختلفة («{keep.unit}» و «{p.unit}»). "
                "وحّد الوحدة أولاً أو حوّل الكميات يدوياً."
            )
        if p.kind != keep.kind:
            # اسمح بدمج مخزني+مخزني فقط، أو نهائي+نهائي؛ خلط الأنواع يُرفض
            raise CatalogError(
                f"لا يمكن دمج «{p.name_ar}» مع «{keep.name_ar}»: نوع مختلف "
                f"(مخزني/نهائي). حوّل النوع أولاً إن لزم."
            )

    name = (new_name or "").strip() or keep.name_ar
    if len(name) < 1:
        raise CatalogError("اسم الصنف المدمج مطلوب.")
    keep.name_ar = name
    keep.is_active = True

    source_ids = [int(p.id) for p in sources]
    _repoint_references(db, keep_id=keep_id, source_ids=source_ids)
    _merge_stock(db, keep_id=keep_id, source_ids=source_ids)
    _merge_bom_as_component(db, keep_id=keep_id, source_ids=source_ids)
    _merge_bom_as_parent(db, keep_id=keep_id, source_ids=source_ids)

    for sid in source_ids:
        src = db.get(Product, sid)
        if src is not None:
            db.delete(src)
    db.flush()
    db.refresh(keep)
    return keep


def _repoint(
    db: Session,
    *,
    table_model,
    column,
    keep_id: int,
    source_ids: list[int],
) -> None:
    db.execute(
        update(table_model)
        .where(column.in_(source_ids))
        .values({column.key: keep_id})
    )


def _repoint_references(db: Session, *, keep_id: int, source_ids: list[int]) -> None:
    from modules.inventory.models import (
        InventoryLot,
        StockMovement,
        WarehouseTransferLine,
    )
    from modules.payments.models import PurchaseLine
    from modules.payments.purchase_order_models import PurchaseOrderLine
    from modules.refunds.models import SaleReturnLine
    from modules.sales.models import SaleLine

    _repoint(db, table_model=SaleLine, column=SaleLine.product_id, keep_id=keep_id, source_ids=source_ids)
    _repoint(
        db,
        table_model=PurchaseLine,
        column=PurchaseLine.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    _repoint(
        db,
        table_model=SaleReturnLine,
        column=SaleReturnLine.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    _repoint(
        db,
        table_model=PurchaseOrderLine,
        column=PurchaseOrderLine.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    _repoint(
        db,
        table_model=StockMovement,
        column=StockMovement.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    _repoint(
        db,
        table_model=InventoryLot,
        column=InventoryLot.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    _repoint(
        db,
        table_model=WarehouseTransferLine,
        column=WarehouseTransferLine.product_id,
        keep_id=keep_id,
        source_ids=source_ids,
    )
    # جداول اختيارية — لا تفشل الدمج إن تغيّر الاسم/الجدول
    optional: list[tuple[str, str, str]] = [
        ("modules.shop.models", "ShopProductRating", "product_id"),
        ("modules.hotel.booking_models", "HotelBookingService", "product_id"),
        ("modules.hotel.laundry_models", "HotelLaundryItem", "product_id"),
    ]
    import importlib

    for mod_name, cls_name, col_name in optional:
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name)
            col = getattr(cls, col_name)
            db.execute(update(cls).where(col.in_(source_ids)).values({col_name: keep_id}))
        except Exception:  # noqa: BLE001
            continue
    db.flush()


def _merge_stock(db: Session, *, keep_id: int, source_ids: list[int]) -> None:
    """يجمع أرصدة StockBalance ثم يعيد المواءمة من الحركات."""
    from modules.inventory.models import StockBalance
    from modules.inventory.service import reconcile_stock_balance

    src_rows = list(
        db.scalars(select(StockBalance).where(StockBalance.product_id.in_(source_ids))).all()
    )
    warehouses: set[int] = set()
    for row in src_rows:
        wid = int(row.warehouse_id)
        warehouses.add(wid)
        keep_row = db.get(
            StockBalance, {"warehouse_id": wid, "product_id": keep_id}
        )
        qty = Decimal(str(row.quantity or 0))
        if keep_row is None:
            db.add(
                StockBalance(
                    warehouse_id=wid,
                    product_id=keep_id,
                    quantity=qty,
                )
            )
        else:
            keep_row.quantity = (
                Decimal(str(keep_row.quantity or 0)) + qty
            ).quantize(Decimal("0.0001"))
        db.delete(row)
    db.flush()
    # أرصدة keep أيضاً للمخازن التي كان فيها فقط
    for wid in warehouses:
        try:
            reconcile_stock_balance(db, keep_id, wid)
        except Exception:  # noqa: BLE001
            pass
    # صفّر أي بقايا مصدر
    db.execute(delete(StockBalance).where(StockBalance.product_id.in_(source_ids)))
    db.flush()


def _merge_bom_as_component(db: Session, *, keep_id: int, source_ids: list[int]) -> None:
    """نقل مكوّنات التركيبة: إن وُجد نفس الأب للصنف المُبقى، اجمع الكميات."""
    lines = list(
        db.scalars(
            select(BillOfMaterialsLine).where(
                BillOfMaterialsLine.component_product_id.in_(source_ids)
            )
        ).all()
    )
    for line in lines:
        parent_id = int(line.parent_product_id)
        if parent_id == keep_id:
            # لا تستخدم منتجاً كمكون لنفسه
            db.delete(line)
            continue
        existing = db.scalar(
            select(BillOfMaterialsLine).where(
                BillOfMaterialsLine.parent_product_id == parent_id,
                BillOfMaterialsLine.component_product_id == keep_id,
            )
        )
        if existing is not None:
            existing.qty_per_parent = (
                Decimal(str(existing.qty_per_parent or 0))
                + Decimal(str(line.qty_per_parent or 0))
            ).quantize(Decimal("0.0001"))
            db.delete(line)
        else:
            line.component_product_id = keep_id
    db.flush()


def _merge_bom_as_parent(db: Session, *, keep_id: int, source_ids: list[int]) -> None:
    """إن كان المصدر أباً لتركيبة: انقل البنود إلى الصنف المُبقى (دمج كميات المكوّن)."""
    parent_lines = list(
        db.scalars(
            select(BillOfMaterialsLine).where(
                BillOfMaterialsLine.parent_product_id.in_(source_ids)
            )
        ).all()
    )
    for line in parent_lines:
        comp_id = int(line.component_product_id)
        if comp_id in source_ids:
            comp_id = keep_id
        if comp_id == keep_id:
            db.delete(line)
            continue
        existing = db.scalar(
            select(BillOfMaterialsLine).where(
                BillOfMaterialsLine.parent_product_id == keep_id,
                BillOfMaterialsLine.component_product_id == comp_id,
            )
        )
        if existing is not None:
            existing.qty_per_parent = (
                Decimal(str(existing.qty_per_parent or 0))
                + Decimal(str(line.qty_per_parent or 0))
            ).quantize(Decimal("0.0001"))
            db.delete(line)
        else:
            line.parent_product_id = keep_id
            line.component_product_id = comp_id
    db.flush()

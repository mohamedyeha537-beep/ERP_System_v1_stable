"""فواتير مشتريات مستلزمات الفندق — إدخال وتعديل وحذف مع أثر مخزن الفندق."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import Product
from modules.hotel.supply_service import (
    ensure_hotel_warehouse,
    list_hotel_supply_stock,
)
from modules.inventory.service import InsufficientStock
from modules.payments.models import Purchase, PurchaseKind
from modules.payments.purchase_edit import (
    PurchaseEditError,
    edit_inventory_purchase,
)
from modules.payments.service import (
    InventoryPurchaseLineIn,
    PaymentsError,
    delete_purchase,
    record_inventory_purchase,
)
from modules.platform.business_domain import BusinessDomain


class HotelPurchaseError(Exception):
    pass


def list_hotel_purchase_products(
    db: Session, *, extra_product_ids: set[int] | None = None
) -> list[Product]:
    rows = list_hotel_supply_stock(db)
    products = [row["product"] for row in rows if row.get("product") is not None]
    seen = {int(p.id) for p in products}
    extra = {int(pid) for pid in (extra_product_ids or set()) if pid}
    missing = extra - seen
    if missing:
        extras = list(
            db.scalars(select(Product).where(Product.id.in_(missing))).all()
        )
        products.extend(extras)
    products.sort(key=lambda p: (p.name_ar or ""))
    return products


def _hotel_supply_ids(db: Session) -> set[int]:
    return {int(row["product"].id) for row in list_hotel_supply_stock(db)}


def _assert_hotel_supply_lines(
    db: Session,
    lines: list[InventoryPurchaseLineIn],
    *,
    allowed_extra_ids: set[int] | None = None,
) -> None:
    if not lines:
        raise HotelPurchaseError("أضف بنداً واحداً على الأقل لفاتورة شراء الفندق.")
    allowed = _hotel_supply_ids(db) | {
        int(pid) for pid in (allowed_extra_ids or set()) if pid
    }
    for ln in lines:
        pid = int(ln.product_id)
        if pid not in allowed:
            product = db.get(Product, pid)
            name = product.name_ar if product is not None else str(pid)
            raise HotelPurchaseError(
                f"«{name}» ليس من مستلزمات مخزن الفندق. أضفه من صفحة مخزن الفندق أولاً."
            )


def is_hotel_warehouse_purchase(db: Session, purchase: Purchase | None) -> bool:
    if purchase is None or purchase.kind != PurchaseKind.INVENTORY:
        return False
    hotel = ensure_hotel_warehouse(db)
    return purchase.warehouse_id is not None and int(purchase.warehouse_id) == int(
        hotel.id
    )


def get_hotel_purchase(db: Session, purchase_id: int) -> Purchase:
    purchase = db.execute(
        select(Purchase)
        .where(Purchase.id == int(purchase_id))
        .options(
            selectinload(Purchase.lines),
            selectinload(Purchase.payments),
            selectinload(Purchase.method),
            selectinload(Purchase.warehouse),
        )
    ).scalar_one_or_none()
    if not is_hotel_warehouse_purchase(db, purchase):
        raise HotelPurchaseError("فاتورة مشتريات الفندق غير موجودة.")
    assert purchase is not None
    return purchase


def list_hotel_purchases(db: Session, *, limit: int = 2000) -> list[Purchase]:
    hotel = ensure_hotel_warehouse(db)
    stmt = (
        select(Purchase)
        .where(
            Purchase.kind == PurchaseKind.INVENTORY,
            Purchase.warehouse_id == hotel.id,
        )
        .options(
            selectinload(Purchase.lines),
            selectinload(Purchase.method),
            selectinload(Purchase.warehouse),
        )
        .order_by(Purchase.created_at.desc(), Purchase.id.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def create_hotel_purchase(
    db: Session,
    *,
    payment_method_id: int,
    supplier: str | None,
    note: str | None,
    lines: list[InventoryPurchaseLineIn],
    user_id: int | None,
    supplier_phone: str | None = None,
    created_at: datetime | None = None,
    supplier_invoice_ref: str | None = None,
    invoice_image_filename: str | None = None,
    payment_proof_image_filename: str | None = None,
    pay_now_amount: Decimal | None = None,
    pay_now_method_id: int | None = None,
    purchase_custody_only: bool = False,
) -> Purchase:
    hotel = ensure_hotel_warehouse(db)
    _assert_hotel_supply_lines(db, lines)
    try:
        return record_inventory_purchase(
            db,
            payment_method_id=payment_method_id,
            supplier=supplier,
            supplier_phone=supplier_phone,
            note=note,
            lines=lines,
            user_id=user_id,
            warehouse_id=int(hotel.id),
            created_at=created_at,
            supplier_invoice_ref=supplier_invoice_ref,
            invoice_image_filename=invoice_image_filename,
            payment_proof_image_filename=payment_proof_image_filename,
            pay_now_amount=pay_now_amount,
            pay_now_method_id=pay_now_method_id,
            business_domain=BusinessDomain.HOTEL.value,
            filter_domain=BusinessDomain.HOTEL,
            purchase_custody_only=purchase_custody_only,
        )
    except PaymentsError as exc:
        raise HotelPurchaseError(str(exc)) from exc


def edit_hotel_purchase(
    db: Session,
    *,
    purchase_id: int,
    payment_method_id: int,
    supplier: str | None,
    supplier_phone: str | None,
    note: str | None,
    lines: list[InventoryPurchaseLineIn],
    user_id: int | None,
    created_at: datetime | None = None,
    supplier_invoice_ref: str | None = None,
    invoice_image_filename: str | None = None,
    remove_invoice_image: bool = False,
) -> Purchase:
    purchase = get_hotel_purchase(db, purchase_id)
    existing_ids = {
        int(ln.product_id) for ln in (purchase.lines or []) if ln.product_id
    }
    _assert_hotel_supply_lines(db, lines, allowed_extra_ids=existing_ids)
    hotel = ensure_hotel_warehouse(db)
    try:
        updated, _sync = edit_inventory_purchase(
            db,
            purchase_id=int(purchase.id),
            payment_method_id=payment_method_id,
            supplier=supplier,
            supplier_phone=supplier_phone,
            note=note,
            lines=lines,
            warehouse_id=int(hotel.id),
            user_id=user_id,
            created_at=created_at,
            supplier_invoice_ref=supplier_invoice_ref,
            invoice_image_filename=invoice_image_filename,
            remove_invoice_image=remove_invoice_image,
        )
    except (PurchaseEditError, PaymentsError) as exc:
        raise HotelPurchaseError(str(exc)) from exc
    return updated


def delete_hotel_purchase(
    db: Session, *, purchase_id: int, user_id: int | None
) -> None:
    purchase = get_hotel_purchase(db, purchase_id)
    try:
        delete_purchase(
            db,
            int(purchase.id),
            reverse_stock=True,
            user_id=user_id,
            allow_keep_stock=False,
        )
    except InsufficientStock as exc:
        raise HotelPurchaseError(
            "لا يمكن حذف الفاتورة لأن جزءاً من الكمية صُرف من مخزن الفندق. "
            + str(exc)
        ) from exc
    except ValueError as exc:
        raise HotelPurchaseError(str(exc)) from exc

"""مخزن الفندق: إدخال مستلزمات وخصم الاستهلاك بإذن صرف."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import Product, ProductKind, ProductUnit
from modules.catalog.service import CatalogError, ensure_named_unit, unit_name_is_numeric
from modules.hotel.supply_models import (
    HOTEL_SUPPLY_NOTE,
    HotelHousekeepingKitLine,
    HotelLaundryConsumption,
    HotelLaundryRecipeLine,
    HotelSupplyIssue,
    HotelSupplyIssueLine,
)
from modules.inventory.models import (
    StockBalance,
    StockMovement,
    StockMovementType,
    Warehouse,
)
from modules.inventory.service import (
    InsufficientStock,
    WarehouseError,
    apply_movement,
    ensure_balance_row,
    ensure_main_warehouse,
    get_balance,
)

HOTEL_WAREHOUSE_NAME = "مخزن الفندق"
QTY = Decimal("0.0001")
LAUNDRY_WORK_STATUSES = frozenset({"IN_PROGRESS", "READY", "DELIVERED"})


class HotelSupplyError(Exception):
    pass


def _qty(value) -> Decimal:
    try:
        qty = Decimal(str(value)).quantize(QTY)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HotelSupplyError("الكمية غير صالحة.") from exc
    return qty


def get_hotel_warehouse(db: Session) -> Warehouse | None:
    return db.execute(
        select(Warehouse).where(Warehouse.is_hotel.is_(True)).limit(1)
    ).scalar_one_or_none()


def ensure_hotel_warehouse(db: Session) -> Warehouse:
    """ينشئ مخزن الفندق مرة واحدة ويمنع خصم مبيعات المطعم منه."""
    ensure_main_warehouse(db)
    hotel = get_hotel_warehouse(db)
    if hotel is None:
        named = db.execute(
            select(Warehouse).where(Warehouse.name_ar == HOTEL_WAREHOUSE_NAME).limit(1)
        ).scalar_one_or_none()
        if named is not None:
            hotel = named
        else:
            hotel = Warehouse(
                name_ar=HOTEL_WAREHOUSE_NAME,
                is_main=False,
                is_hotel=True,
                is_active=True,
                deduct_sales_enabled=False,
                sort_order=20,
                notes="مستلزمات الفندق: مناديل، منظفات، أدوات، مواد مغسلة",
            )
            db.add(hotel)
            db.flush()
            return hotel
    hotel.is_hotel = True
    hotel.is_active = True
    hotel.deduct_sales_enabled = False
    if not (hotel.name_ar or "").strip():
        hotel.name_ar = HOTEL_WAREHOUSE_NAME
    db.flush()
    return hotel


def normalize_hotel_supply_unit(db: Session, unit: str | None) -> str:
    name = (unit or "").strip() or "قطعة"
    if unit_name_is_numeric(name):
        raise HotelSupplyError(
            "وحدة القياس يجب أن تكون اسماً مثل قطعة أو لتر، وليست رقماً."
        )
    try:
        ensure_named_unit(db, name)
    except CatalogError as exc:
        raise HotelSupplyError(str(exc)) from exc
    return name


def hotel_supply_unit_choices(db: Session) -> list[str]:
    names = [
        (u.name_ar or "").strip()
        for u in db.scalars(
            select(ProductUnit).order_by(ProductUnit.sort_order, ProductUnit.id)
        ).all()
        if (u.name_ar or "").strip()
    ]
    seen = set(names)
    for row in list_hotel_supply_stock(db):
        unit = ((row.get("product").unit if row.get("product") else "") or "").strip()
        if unit and unit not in seen and not unit_name_is_numeric(unit):
            names.append(unit)
            seen.add(unit)
    if "قطعة" not in seen:
        names.insert(0, "قطعة")
    return names


def create_hotel_supply_product(
    db: Session, *, name_ar: str, unit: str = "قطعة"
) -> Product:
    name = (name_ar or "").strip()
    if not name:
        raise HotelSupplyError("اسم المستلزم مطلوب.")
    unit_name = normalize_hotel_supply_unit(db, unit)
    existing = db.execute(
        select(Product)
        .where(Product.name_ar == name, Product.kind == ProductKind.STOCK_ONLY)
        .limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        product = existing
        product.is_active = True
        product.show_in_pos = False
        product.show_in_shop = False
        product.unit = unit_name
        if not (product.notes or "").strip():
            product.notes = HOTEL_SUPPLY_NOTE
    else:
        product = Product(
            name_ar=name,
            kind=ProductKind.STOCK_ONLY,
            unit=unit_name,
            is_active=True,
            show_in_pos=False,
            show_in_shop=False,
            notes=HOTEL_SUPPLY_NOTE,
        )
        db.add(product)
        db.flush()
    hotel = ensure_hotel_warehouse(db)
    ensure_balance_row(db, product.id, hotel.id)
    db.flush()
    return product


def update_hotel_supply_product(
    db: Session, product_id: int, *, name_ar: str, unit: str
) -> Product:
    product = db.get(Product, int(product_id))
    if product is None:
        raise HotelSupplyError("المستلزم غير موجود.")
    allowed_ids = {
        int(row["product"].id)
        for row in list_hotel_supply_stock(db)
        if row.get("product") is not None
    }
    if int(product.id) not in allowed_ids:
        raise HotelSupplyError("هذا الصنف ليس من مستلزمات مخزن الفندق.")
    name = (name_ar or "").strip()
    if not name:
        raise HotelSupplyError("اسم المستلزم مطلوب.")
    clash = db.execute(
        select(Product.id)
        .where(
            Product.name_ar == name,
            Product.kind == ProductKind.STOCK_ONLY,
            Product.id != int(product.id),
        )
        .limit(1)
    ).scalar_one_or_none()
    if clash is not None:
        raise HotelSupplyError("يوجد مستلزم آخر بنفس الاسم.")
    product.name_ar = name
    product.unit = normalize_hotel_supply_unit(db, unit)
    product.is_active = True
    product.show_in_pos = False
    product.show_in_shop = False
    if not (product.notes or "").strip():
        product.notes = HOTEL_SUPPLY_NOTE
    db.flush()
    return product


def list_hotel_supply_stock(db: Session) -> list[dict]:
    hotel = ensure_hotel_warehouse(db)
    rows = list(
        db.scalars(
            select(StockBalance)
            .where(StockBalance.warehouse_id == hotel.id)
            .options(selectinload(StockBalance.warehouse))
        ).all()
    )
    product_ids = {int(r.product_id) for r in rows}
    kit_ids = {
        int(pid)
        for pid in db.scalars(select(HotelHousekeepingKitLine.product_id)).all()
    }
    recipe_ids = {
        int(pid)
        for pid in db.scalars(select(HotelLaundryRecipeLine.product_id)).all()
    }
    product_ids |= kit_ids | recipe_ids
    note_ids = {
        int(pid)
        for pid in db.scalars(
            select(Product.id).where(
                Product.kind == ProductKind.STOCK_ONLY,
                Product.is_active.is_(True),
                Product.notes == HOTEL_SUPPLY_NOTE,
            )
        ).all()
    }
    product_ids |= note_ids
    if not product_ids:
        return []
    products = {
        int(p.id): p
        for p in db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    }
    from modules.inventory.service import _movement_sums_for_warehouse

    sums = _movement_sums_for_warehouse(db, int(hotel.id))
    out: list[dict] = []
    for pid in product_ids:
        product = products.get(pid)
        if product is None:
            continue
        out.append(
            {
                "product": product,
                "quantity": sums.get(pid, Decimal("0")),
            }
        )
    out.sort(key=lambda row: (row["product"].name_ar or ""))
    return out


def _merge_lines(raw_lines: list[dict]) -> dict[int, Decimal]:
    merged: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    for raw in raw_lines or []:
        raw_pid = raw.get("product_id")
        if raw_pid is None or str(raw_pid).strip() == "":
            continue
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError) as exc:
            raise HotelSupplyError("صنف غير صالح.") from exc
        qty = _qty(raw.get("quantity"))
        if qty <= 0:
            continue
        merged[pid] += qty
    return {pid: qty.quantize(QTY) for pid, qty in merged.items() if qty > 0}


def hotel_supply_product_ids(db: Session) -> set[int]:
    return {
        int(row["product"].id)
        for row in list_hotel_supply_stock(db)
        if row.get("product") is not None
    }


def list_hotel_issue_products(
    db: Session, *, extra_product_ids: set[int] | None = None
) -> list[Product]:
    rows = list_hotel_supply_stock(db)
    products = [row["product"] for row in rows if row.get("product") is not None]
    seen = {int(p.id) for p in products}
    extra = {int(pid) for pid in (extra_product_ids or set()) if pid}
    missing = extra - seen
    if missing:
        extras = list(db.scalars(select(Product).where(Product.id.in_(missing))).all())
        products.extend(extras)
    products.sort(key=lambda p: (p.name_ar or ""))
    return products


def _assert_hotel_issue_lines(
    db: Session,
    needs: dict[int, Decimal],
    *,
    allowed_extra_ids: set[int] | None = None,
) -> None:
    allowed = hotel_supply_product_ids(db) | {
        int(pid) for pid in (allowed_extra_ids or set()) if pid
    }
    for pid in needs:
        if pid not in allowed:
            product = db.get(Product, pid)
            name = product.name_ar if product is not None else str(pid)
            raise HotelSupplyError(
                f"«{name}» ليس من مستلزمات مخزن الفندق. أضفه من صفحة مخزن الفندق أولاً."
            )
        _require_stock_product(db, pid)


def _require_stock_product(db: Session, product_id: int) -> Product:
    product = db.get(Product, int(product_id))
    if product is None or not product.is_active:
        raise HotelSupplyError("الصنف غير موجود أو غير نشط.")
    if product.kind != ProductKind.STOCK_ONLY:
        raise HotelSupplyError(
            f"«{product.name_ar}» ليس صنفاً مخزنياً. أضف المستلزم كصنف مخزني فقط."
        )
    return product


def _assert_available(db: Session, warehouse_id: int, needs: dict[int, Decimal]) -> None:
    for pid, need in needs.items():
        product = _require_stock_product(db, pid)
        available = get_balance(db, pid, warehouse_id)
        if available + Decimal("0.00005") < need:
            raise HotelSupplyError(
                f"رصيد غير كافٍ للصنف «{product.name_ar}»: المطلوب {need} والمتاح {available}"
            )


def _issue_note(note: str | None, issue_id: int) -> str:
    return (note or "").strip() or f"إذن صرف #{issue_id}"


def _restore_issue_line_lots(
    db: Session, *, issue: HotelSupplyIssue, line: HotelSupplyIssueLine
) -> None:
    from modules.inventory.lots import restore_lots_for_stock_movement

    qty = _qty(line.quantity)
    if qty <= 0:
        return
    movement_id = getattr(line, "stock_movement_id", None)
    if movement_id:
        restore_lots_for_stock_movement(
            db, stock_movement_id=int(movement_id), quantity=qty
        )
        return
    notes = {
        _issue_note(issue.note, int(issue.id)),
        f"صرف استهلاك #{issue.id}",
        (issue.note or "").strip(),
    }
    notes.discard("")
    remaining = qty
    movements = list(
        db.scalars(
            select(StockMovement)
            .where(
                StockMovement.product_id == int(line.product_id),
                StockMovement.warehouse_id == int(issue.warehouse_id),
                StockMovement.movement_type == StockMovementType.CONSUMPTION,
                StockMovement.quantity < 0,
                StockMovement.note.in_(notes),
            )
            .order_by(StockMovement.id.desc())
        ).all()
    )
    for mv in movements:
        if remaining <= 0:
            break
        restored = restore_lots_for_stock_movement(
            db, stock_movement_id=int(mv.id), quantity=remaining
        )
        remaining -= restored


def _apply_issue_lines(
    db: Session,
    *,
    issue: HotelSupplyIssue,
    needs: dict[int, Decimal],
    user_id: int | None,
    reverse: bool = False,
) -> None:
    hotel_id = int(issue.warehouse_id)
    sign = Decimal("1") if reverse else Decimal("-1")
    reason = "عكس إذن صرف فندق" if reverse else "إذن صرف فندق"
    line_by_product = {
        int(line.product_id): line for line in list(issue.lines or [])
    }
    try:
        for pid, qty in needs.items():
            if reverse:
                line = line_by_product.get(int(pid))
                if line is not None:
                    _restore_issue_line_lots(db, issue=issue, line=line)
            mv = apply_movement(
                db,
                product_id=pid,
                quantity_delta=sign * qty,
                movement_type=StockMovementType.CONSUMPTION,
                user_id=user_id,
                warehouse_id=hotel_id,
                reason_label=reason,
                note=_issue_note(issue.note, int(issue.id)),
            )
            if not reverse:
                line = HotelSupplyIssueLine(
                    issue_id=issue.id,
                    product_id=pid,
                    quantity=qty,
                    stock_movement_id=int(mv.id),
                )
                db.add(line)
                issue.lines.append(line)
    except InsufficientStock as exc:
        raise HotelSupplyError(str(exc)) from exc
    db.flush()


def _clip_issued_to(issued_to: str | None) -> str | None:
    text = (issued_to or "").strip()
    if not text:
        return None
    if len(text) > 160:
        raise HotelSupplyError("جهة الصرف أطول من 160 حرفاً.")
    return text


def get_hotel_supply_issue(
    db: Session, issue_id: int, *, for_update: bool = False
) -> HotelSupplyIssue:
    stmt = (
        select(HotelSupplyIssue)
        .where(HotelSupplyIssue.id == int(issue_id))
        .options(
            selectinload(HotelSupplyIssue.lines).selectinload(HotelSupplyIssueLine.product)
        )
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    issue = db.execute(stmt).scalar_one_or_none()
    if issue is None:
        raise HotelSupplyError("إذن الصرف غير موجود.")
    return issue


def issue_hotel_consumption(
    db: Session,
    *,
    lines: list[dict],
    note: str | None,
    user_id: int | None,
    issued_to: str | None = None,
    created_at: datetime | None = None,
) -> HotelSupplyIssue:
    hotel = ensure_hotel_warehouse(db)
    needs = _merge_lines(lines)
    if not needs:
        raise HotelSupplyError("أضف بنداً واحداً على الأقل لإذن الصرف.")
    _assert_hotel_issue_lines(db, needs)
    _assert_available(db, hotel.id, needs)
    issue = HotelSupplyIssue(
        warehouse_id=hotel.id,
        issued_to=_clip_issued_to(issued_to),
        note=(note or "").strip() or None,
        created_by_id=user_id,
    )
    if created_at is not None:
        issue.created_at = created_at
    db.add(issue)
    db.flush()
    _apply_issue_lines(db, issue=issue, needs=needs, user_id=user_id)
    db.refresh(issue)
    return issue


def edit_hotel_supply_issue(
    db: Session,
    *,
    issue_id: int,
    lines: list[dict],
    note: str | None,
    user_id: int | None,
    issued_to: str | None = None,
    created_at: datetime | None = None,
) -> HotelSupplyIssue:
    issue = get_hotel_supply_issue(db, issue_id, for_update=True)
    old_needs = {
        int(line.product_id): _qty(line.quantity)
        for line in issue.lines
        if _qty(line.quantity) > 0
    }
    extra_ids = set(old_needs)
    needs = _merge_lines(lines)
    if not needs:
        raise HotelSupplyError("أضف بنداً واحداً على الأقل لإذن الصرف.")
    _assert_hotel_issue_lines(db, needs, allowed_extra_ids=extra_ids)
    _apply_issue_lines(
        db, issue=issue, needs=old_needs, user_id=user_id, reverse=True
    )
    for line in list(issue.lines):
        db.delete(line)
    db.flush()
    _assert_available(db, int(issue.warehouse_id), needs)
    issue.issued_to = _clip_issued_to(issued_to)
    issue.note = (note or "").strip() or None
    if created_at is not None:
        issue.created_at = created_at
    db.flush()
    _apply_issue_lines(db, issue=issue, needs=needs, user_id=user_id)
    db.refresh(issue)
    return get_hotel_supply_issue(db, int(issue.id))


def delete_hotel_supply_issue(
    db: Session, *, issue_id: int, user_id: int | None
) -> None:
    issue = get_hotel_supply_issue(db, issue_id, for_update=True)
    old_needs = {
        int(line.product_id): _qty(line.quantity)
        for line in issue.lines
        if _qty(line.quantity) > 0
    }
    if old_needs:
        _apply_issue_lines(
            db, issue=issue, needs=old_needs, user_id=user_id, reverse=True
        )
    db.delete(issue)
    db.flush()


def list_hotel_supply_issues(db: Session, *, limit: int = 200) -> list[HotelSupplyIssue]:
    return list(
        db.scalars(
            select(HotelSupplyIssue)
            .options(
                selectinload(HotelSupplyIssue.lines).selectinload(
                    HotelSupplyIssueLine.product
                )
            )
            .order_by(HotelSupplyIssue.id.desc())
            .limit(max(1, min(int(limit or 200), 500)))
        ).all()
    )


def list_recent_issues(db: Session, *, limit: int = 20) -> list[HotelSupplyIssue]:
    return list_hotel_supply_issues(db, limit=limit)


def list_housekeeping_kit(db: Session) -> list[HotelHousekeepingKitLine]:
    return list(
        db.scalars(
            select(HotelHousekeepingKitLine)
            .options(selectinload(HotelHousekeepingKitLine.product))
            .order_by(HotelHousekeepingKitLine.id)
        ).all()
    )


def save_housekeeping_kit(db: Session, lines: list[dict]) -> None:
    needs = _merge_lines(lines)
    for pid in needs:
        _require_stock_product(db, pid)
        ensure_balance_row(db, pid, ensure_hotel_warehouse(db).id)
    for row in list(db.scalars(select(HotelHousekeepingKitLine)).all()):
        db.delete(row)
    db.flush()
    for pid, qty in needs.items():
        db.add(HotelHousekeepingKitLine(product_id=pid, quantity=qty))
    db.flush()


def consume_housekeeping_kit(
    db: Session, *, room_id: int, user_id: int | None
) -> str | None:
    """يخصم طقم التنظيف. النقص لا يمنع جاهزية الشقة."""
    kit = list_housekeeping_kit(db)
    if not kit:
        return None
    hotel = ensure_hotel_warehouse(db)
    needs = {int(line.product_id): _qty(line.quantity) for line in kit if _qty(line.quantity) > 0}
    if not needs:
        return None
    try:
        _assert_available(db, hotel.id, needs)
    except HotelSupplyError as exc:
        return str(exc)
    note = f"طقم تنظيف شقة #{room_id}"
    try:
        for pid, qty in needs.items():
            apply_movement(
                db,
                product_id=pid,
                quantity_delta=-qty,
                movement_type=StockMovementType.CONSUMPTION,
                user_id=user_id,
                warehouse_id=hotel.id,
                reason_label="تنظيف شقة",
                note=note,
            )
    except InsufficientStock as exc:
        return str(exc)
    db.flush()
    return None


def list_laundry_recipes(db: Session) -> dict[int, list[HotelLaundryRecipeLine]]:
    rows = list(
        db.scalars(
            select(HotelLaundryRecipeLine).options(
                selectinload(HotelLaundryRecipeLine.product)
            )
        ).all()
    )
    grouped: dict[int, list[HotelLaundryRecipeLine]] = defaultdict(list)
    for row in rows:
        grouped[int(row.laundry_item_id)].append(row)
    return grouped


def save_laundry_recipe(
    db: Session, *, laundry_item_id: int, lines: list[dict]
) -> None:
    from modules.hotel.laundry_models import HotelLaundryItem

    item = db.get(HotelLaundryItem, int(laundry_item_id))
    if item is None:
        raise HotelSupplyError("صنف المغسلة غير موجود.")
    needs = _merge_lines(lines)
    hotel = ensure_hotel_warehouse(db)
    for pid in needs:
        _require_stock_product(db, pid)
        ensure_balance_row(db, pid, hotel.id)
    existing = list(
        db.scalars(
            select(HotelLaundryRecipeLine).where(
                HotelLaundryRecipeLine.laundry_item_id == int(laundry_item_id)
            )
        ).all()
    )
    for row in existing:
        db.delete(row)
    db.flush()
    for pid, qty in needs.items():
        db.add(
            HotelLaundryRecipeLine(
                laundry_item_id=int(laundry_item_id),
                product_id=pid,
                quantity=qty,
            )
        )
    db.flush()


def _laundry_material_needs(db: Session, sale_id: int) -> dict[int, Decimal]:
    from modules.hotel.laundry_models import HotelLaundryItem
    from modules.sales.models import SaleLine

    recipes = list_laundry_recipes(db)
    if not recipes:
        return {}
    items_by_product = {
        int(item.product_id): item
        for item in db.scalars(
            select(HotelLaundryItem).where(HotelLaundryItem.product_id.is_not(None))
        ).all()
        if item.product_id
    }
    needs: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    sale_lines = list(
        db.scalars(select(SaleLine).where(SaleLine.sale_id == int(sale_id))).all()
    )
    for line in sale_lines:
        item = items_by_product.get(int(line.product_id))
        if item is None:
            continue
        recipe = recipes.get(int(item.id)) or []
        pieces = _qty(line.quantity)
        for rec in recipe:
            needs[int(rec.product_id)] += (_qty(rec.quantity) * pieces).quantize(QTY)
    return {pid: qty.quantize(QTY) for pid, qty in needs.items() if qty > 0}


def consume_laundry_order_materials(db: Session, service_id: int) -> None:
    """خصم مواد المغسلة يتم بإذن صرف، وليس تلقائياً عند بدء الطلب."""
    return


def restore_laundry_order_materials(db: Session, service_id: int) -> None:
    cons = db.execute(
        select(HotelLaundryConsumption)
        .where(HotelLaundryConsumption.service_id == int(service_id))
        .options(selectinload(HotelLaundryConsumption.lines))
    ).scalar_one_or_none()
    if cons is None:
        return
    hotel = ensure_hotel_warehouse(db)
    for line in list(cons.lines or []):
        apply_movement(
            db,
            product_id=int(line.product_id),
            quantity_delta=_qty(line.quantity),
            movement_type=StockMovementType.CONSUMPTION,
            user_id=None,
            warehouse_id=hotel.id,
            sale_id=cons.sale_id,
            reason_label="إرجاع مواد مغسلة",
            note=f"عكس استهلاك مغسلة #{service_id}",
        )
    db.delete(cons)
    db.flush()


def apply_laundry_status_stock(
    db: Session, service_id: int, *, previous: str, current: str
) -> None:
    prev = (previous or "").strip().upper()
    cur = (current or "").strip().upper()
    if cur in LAUNDRY_WORK_STATUSES and prev not in LAUNDRY_WORK_STATUSES:
        consume_laundry_order_materials(db, service_id)
    elif cur == "RECEIVED" and prev in LAUNDRY_WORK_STATUSES:
        restore_laundry_order_materials(db, service_id)

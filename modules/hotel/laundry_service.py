"""خدمة المغسلة — كتالوج متعدد الأسعار وقيد الطلب على حساب الشقة."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.catalog.models import Product, ProductKind
from modules.hotel.laundry_models import (
    LAUNDRY_OPTION_LABELS,
    LAUNDRY_OPTION_PRESS,
    LAUNDRY_OPTION_WASH,
    LAUNDRY_OPTION_WASH_PRESS,
    LAUNDRY_STATUS_DELIVERED,
    LAUNDRY_STATUS_IN_PROGRESS,
    LAUNDRY_STATUS_LABELS,
    LAUNDRY_STATUS_READY,
    LAUNDRY_STATUS_RECEIVED,
    LAUNDRY_STATUSES,
    HotelLaundryItem,
)
from modules.sales.models import Sale, SaleContext, SaleLine, SaleSource, SaleStatus


class LaundryError(Exception):
    """خطأ في خدمة المغسلة."""


def sale_is_hotel_laundry(db: Session, sale: Sale | None) -> bool:
    """فاتورة مغسلة فندق — على حساب الحجز/الشقة وليست لتسوية المطعم."""
    if sale is None:
        return False

    from modules.hotel.folio import is_laundry_service

    # خدمة مربوطة على الحجز بكود مغسلة
    try:
        from modules.hotel.booking_models import HotelBookingService

        svc = db.scalar(
            select(HotelBookingService).where(
                HotelBookingService.sale_id == int(sale.id)
            )
        )
        if svc is not None:
            code = (getattr(svc, "service_code", None) or "").strip().upper()
            if code == "LAUNDRY" or is_laundry_service(getattr(svc, "name_ar", None)):
                return True
    except Exception:  # noqa: BLE001
        pass

    # قيد شقة موسوم كمغسلة
    try:
        from modules.hotel.models import RoomCharge

        rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == int(sale.id)))
        if rc is not None:
            code = (getattr(rc, "service_code", None) or "").strip().upper()
            if code == "LAUNDRY" or is_laundry_service(getattr(rc, "note", None)):
                return True
    except Exception:  # noqa: BLE001
        pass

    lines = list(getattr(sale, "lines", None) or [])
    if not lines:
        note = getattr(sale, "notes", None) or getattr(sale, "note", None)
        return is_laundry_service(str(note or ""))

    laundry_n = 0
    other_n = 0
    for ln in lines:
        product = getattr(ln, "product", None)
        if product is None and getattr(ln, "product_id", None):
            product = db.get(Product, int(ln.product_id))
        name = (
            (getattr(product, "name_ar", None) if product is not None else None)
            or getattr(ln, "product_name", None)
            or getattr(ln, "name_ar", None)
            or ""
        )
        if is_laundry_service(str(name)):
            laundry_n += 1
        else:
            other_n += 1
    if laundry_n <= 0:
        return False
    # مختلطة → ليست مغسلة خالصة
    return other_n == 0


def close_laundry_room_charge_if_open(db: Session, sale_id: int) -> None:
    """يغلق قيد الشقة المفتوح للمغسلة — الدين يبقى على الحجز فقط."""
    from datetime import datetime, timezone

    from modules.hotel.models import RoomCharge

    rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == int(sale_id)))
    if rc is None:
        return
    code = (getattr(rc, "service_code", None) or "").strip().upper()
    if code != "LAUNDRY":
        rc.service_code = "LAUNDRY"
    if rc.is_settled:
        return
    rc.is_settled = True
    rc.settled_at = datetime.now(timezone.utc)
    note = (rc.note or "").strip()
    tag = "مغسلة — على حساب الحجز (ليست تسوية مطعم)"
    if tag not in note:
        rc.note = f"{note} · {tag}".strip(" ·") if note else tag
    db.flush()


OPTION_PRICE_ATTR = {
    LAUNDRY_OPTION_WASH: "price_wash",
    LAUNDRY_OPTION_PRESS: "price_press",
    LAUNDRY_OPTION_WASH_PRESS: "price_wash_press",
}

OPTION_EXPRESS_PRICE_ATTR = {
    LAUNDRY_OPTION_WASH: "price_wash_express",
    LAUNDRY_OPTION_PRESS: "price_press_express",
    LAUNDRY_OPTION_WASH_PRESS: "price_wash_press_express",
}


@dataclass
class LaundryCartLine:
    item_id: int
    option: str
    quantity: Decimal
    express: bool = False


def list_laundry_items(db: Session, *, only_active: bool = True) -> list[HotelLaundryItem]:
    q = select(HotelLaundryItem).order_by(
        HotelLaundryItem.sort_order, HotelLaundryItem.name_ar
    )
    if only_active:
        q = q.where(HotelLaundryItem.is_active.is_(True))
    return list(db.scalars(q).all())


def get_laundry_item(db: Session, item_id: int) -> HotelLaundryItem | None:
    return db.get(HotelLaundryItem, item_id)


def _dec_price(raw) -> Decimal | None:
    if raw is None or str(raw).strip() == "":
        return None
    val = Decimal(str(raw)).quantize(Decimal("0.001"))
    if val < 0:
        raise LaundryError("السعر لا يمكن أن يكون سالباً.")
    return val


def _ensure_laundry_product(db: Session, item: HotelLaundryItem) -> Product:
    """يربط صنفاً مخفياً في الكتالوج لأسطر الفاتورة (بدون ظهور في POS)."""
    name = f"مغسلة — {item.name_ar}"
    prices = [
        p
        for p in (
            item.price_wash,
            item.price_press,
            item.price_wash_press,
            item.price_wash_express,
            item.price_press_express,
            item.price_wash_press_express,
        )
        if p is not None
    ]
    sell = min(prices) if prices else Decimal("0")
    product = db.get(Product, item.product_id) if item.product_id else None
    if product is None:
        product = Product(
            name_ar=name,
            kind=ProductKind.FINAL_SELLABLE,
            unit="قطعة",
            sell_price=sell,
            is_active=True,
            show_in_pos=False,
            show_in_shop=False,
            notes="صنف مغسلة تلقائي — لا يُباع من نقطة البيع",
        )
        db.add(product)
        db.flush()
        item.product_id = product.id
    else:
        product.name_ar = name
        product.sell_price = sell
        product.is_active = bool(item.is_active)
        product.show_in_pos = False
        product.show_in_shop = False
        if item.icon_filename:
            product.image_filename = item.icon_filename
    return product


def save_laundry_item(
    db: Session,
    *,
    name_ar: str,
    price_wash=None,
    price_press=None,
    price_wash_press=None,
    price_wash_express=None,
    price_press_express=None,
    price_wash_press_express=None,
    item_id: int | None = None,
    sort_order: int = 0,
    is_active: bool = True,
    icon_filename: str | None = None,
    clear_icon: bool = False,
) -> HotelLaundryItem:
    name = (name_ar or "").strip()
    if not name:
        raise LaundryError("اسم الصنف مطلوب.")
    pw = _dec_price(price_wash)
    pp = _dec_price(price_press)
    pwp = _dec_price(price_wash_press)
    pwe = _dec_price(price_wash_express)
    ppe = _dec_price(price_press_express)
    pwpe = _dec_price(price_wash_press_express)
    if pw is None and pp is None and pwp is None:
        raise LaundryError("حدّد سعراً عادياً واحداً على الأقل (غسيل أو مكوى أو غسيل ومكوى).")
    # مستعجل فقط إن وُجد سعر عادي لنفس الخيار
    if pwe is not None and pw is None:
        raise LaundryError("لا يمكن تعيين سعر مستعجل للغسيل بدون سعر غسيل عادي.")
    if ppe is not None and pp is None:
        raise LaundryError("لا يمكن تعيين سعر مستعجل للمكوى بدون سعر مكوى عادي.")
    if pwpe is not None and pwp is None:
        raise LaundryError(
            "لا يمكن تعيين سعر مستعجل لغسيل ومكوى بدون السعر العادي لنفس الخيار."
        )

    if item_id:
        item = db.get(HotelLaundryItem, item_id)
        if item is None:
            raise LaundryError("الصنف غير موجود.")
    else:
        item = HotelLaundryItem()
        db.add(item)

    item.name_ar = name
    item.price_wash = pw
    item.price_press = pp
    item.price_wash_press = pwp
    item.price_wash_express = pwe
    item.price_press_express = ppe
    item.price_wash_press_express = pwpe
    item.sort_order = int(sort_order or 0)
    item.is_active = bool(is_active)
    if clear_icon:
        item.icon_filename = None
    elif icon_filename:
        item.icon_filename = icon_filename
    db.flush()
    _ensure_laundry_product(db, item)
    db.flush()
    return item


def set_laundry_item_active(db: Session, item_id: int, *, active: bool) -> None:
    item = db.get(HotelLaundryItem, item_id)
    if item is None:
        raise LaundryError("الصنف غير موجود.")
    item.is_active = active
    if item.product_id:
        product = db.get(Product, item.product_id)
        if product is not None:
            product.is_active = active


def delete_laundry_item(db: Session, item_id: int) -> None:
    item = db.get(HotelLaundryItem, item_id)
    if item is None:
        raise LaundryError("الصنف غير موجود.")
    if item.product_id:
        product = db.get(Product, item.product_id)
        if product is not None:
            product.is_active = False
            product.show_in_pos = False
    db.delete(item)


def item_option_price(
    item: HotelLaundryItem, option: str, *, express: bool = False
) -> Decimal | None:
    mapping = OPTION_EXPRESS_PRICE_ATTR if express else OPTION_PRICE_ATTR
    attr = mapping.get((option or "").strip())
    if not attr:
        return None
    val = getattr(item, attr, None)
    return Decimal(str(val)).quantize(Decimal("0.001")) if val is not None else None


def item_enabled_options(item: HotelLaundryItem) -> list[dict]:
    out = []
    for key, label in LAUNDRY_OPTION_LABELS.items():
        price = item_option_price(item, key, express=False)
        if price is None:
            continue
        express_price = item_option_price(item, key, express=True)
        out.append(
            {
                "key": key,
                "label": label,
                "price": price,
                "express_price": express_price,
                "express_available": express_price is not None,
            }
        )
    return out


def laundry_icon_public_url(icon_filename: str | None) -> str | None:
    from modules.catalog.uploads import product_image_public_url

    return product_image_public_url(icon_filename)


def save_laundry_icon(upload, static_root: Path) -> str:
    from modules.catalog.uploads import save_product_image

    return save_product_image(upload, static_root)


def seed_default_laundry_items(db: Session) -> None:
    """أصناف تجريبية إن كان الجدول فارغاً."""
    if db.scalar(select(HotelLaundryItem.id).limit(1)) is not None:
        return
    defaults = (
        ("قميص", "8", "5", "12"),
        ("بنطلون", "10", "6", "14"),
        ("تي شيرت", "7", "4", "10"),
        ("جلباب", "15", "8", "20"),
        ("فستان", "18", "10", "25"),
    )
    for i, (name, wash, press, both) in enumerate(defaults):
        save_laundry_item(
            db,
            name_ar=name,
            price_wash=wash,
            price_press=press,
            price_wash_press=both,
            sort_order=i * 10,
            is_active=True,
        )


def _parse_cart_lines(raw_lines: Iterable[dict | LaundryCartLine]) -> list[LaundryCartLine]:
    lines: list[LaundryCartLine] = []
    for row in raw_lines:
        if isinstance(row, LaundryCartLine):
            lines.append(row)
            continue
        try:
            item_id = int(row.get("item_id") or row.get("id") or 0)
            option = str(row.get("option") or "").strip()
            qty = Decimal(str(row.get("quantity") or row.get("qty") or 1))
            express_raw = row.get("express")
            if isinstance(express_raw, str):
                express = express_raw.strip().lower() in ("1", "true", "yes", "on")
            else:
                express = bool(express_raw)
        except (TypeError, ValueError, Exception) as exc:
            raise LaundryError("سطر طلب مغسلة غير صالح.") from exc
        if item_id <= 0 or option not in LAUNDRY_OPTION_LABELS:
            raise LaundryError("صنف أو خيار غير صالح في السلة.")
        if qty <= 0:
            raise LaundryError("الكمية يجب أن تكون أكبر من صفر.")
        lines.append(
            LaundryCartLine(
                item_id=item_id, option=option, quantity=qty, express=express
            )
        )
    if not lines:
        raise LaundryError("أضِف صنفاً واحداً على الأقل للطلب.")
    return lines


def charge_laundry_to_room(
    db: Session,
    *,
    room_id: int,
    lines: Iterable[dict | LaundryCartLine],
    user_id: int | None,
    note: str | None = None,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
) -> Sale:
    """ينشئ فاتورة مغسلة ويقيّدها على حساب الشقة (بند ملخّص على الحجز)."""
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.booking_service import (
        BookingError,
        add_booking_service,
        primary_staying_guest_contact,
    )
    from modules.hotel.models import HotelRoom
    from modules.sales.service import _recalc_sale_total, complete_sale

    room = db.get(HotelRoom, int(room_id))
    if room is None or not room.is_active:
        raise LaundryError("الشقة غير موجودة أو غير نشطة.")

    booking = db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == int(room_id),
            HotelBooking.booking_status == BookingStatus.CHECKED_IN,
        )
        .order_by(HotelBooking.id.desc())
        .limit(1)
    )
    if booking is None:
        raise LaundryError("لا يوجد نزيل مسكّن في هذه الشقة.")

    guest_name, _guest_phone = primary_staying_guest_contact(booking)

    cart = _parse_cart_lines(lines)
    sale = Sale(
        status=SaleStatus.DRAFT,
        total=Decimal("0"),
        source=SaleSource.POS,
        created_by_id=user_id,
        context_type=SaleContext.ROOM,
        booking_id=int(booking.id),
    )
    db.add(sale)
    db.flush()

    for cl in cart:
        item = db.get(HotelLaundryItem, cl.item_id)
        if item is None or not item.is_active:
            raise LaundryError(f"الصنف #{cl.item_id} غير متاح.")
        price = item_option_price(item, cl.option, express=bool(cl.express))
        if price is None:
            if cl.express:
                raise LaundryError(
                    f"لا يوجد سعر مستعجل لـ«{LAUNDRY_OPTION_LABELS.get(cl.option, cl.option)}» "
                    f"على صنف «{item.name_ar}» — راجع إدارة الأصناف."
                )
            raise LaundryError(
                f"خيار «{LAUNDRY_OPTION_LABELS.get(cl.option, cl.option)}» "
                f"غير متاح لصنف «{item.name_ar}»."
            )
        product = _ensure_laundry_product(db, item)
        qty = Decimal(str(cl.quantity)).quantize(Decimal("0.0001"))
        line_total = (qty * price).quantize(Decimal("0.001"))
        opt_label = LAUNDRY_OPTION_LABELS[cl.option]
        if cl.express:
            opt_label = f"{opt_label} · مستعجل"
        db.add(
            SaleLine(
                sale_id=sale.id,
                product_id=product.id,
                quantity=qty,
                unit_price=price,
                line_total=line_total,
                line_note=opt_label,
            )
        )
    db.flush()
    _recalc_sale_total(db, sale)
    complete_sale(
        db,
        sale.id,
        user_id,
        pos_shift_id=None,
        room_id=int(room_id),
        guest_name=guest_name,
        note="فاتورة مغسلة",
    )
    sale = db.get(Sale, sale.id)
    assert sale is not None

    label = f"فاتورة مغسلة #{int(sale.id)}"
    note_parts = ["طلب مغسلة من جلسة المغسلة"]
    if (note or "").strip():
        note_parts.append((note or "").strip())
    try:
        svc = add_booking_service(
            db,
            int(booking.id),
            name_ar=label,
            quantity=Decimal("1"),
            unit_price=Decimal(str(sale.total)),
            sale_id=int(sale.id),
            notes=" · ".join(note_parts),
            user_id=user_id,
            notify=False,
            charged_to_guest=True,
            service_code="LAUNDRY",
        )
        try:
            svc.laundry_status = LAUNDRY_STATUS_RECEIVED
            db.flush()
        except Exception:  # noqa: BLE001
            # عمود laundry_status قد لا يكون مرقّعاً بعد على بعض البيئات
            pass
    except BookingError as exc:
        raise LaundryError(str(exc)) from exc

    # المغسلة ليست تسوية مطعم — أغلق قيد الشقة إن وُجد ليبقى الدين على الحجز فقط
    close_laundry_room_charge_if_open(db, int(sale.id))

    # إن كان للحجز شركة/نزيل برصيد محفظة: خصم تلقائي فور القيد (مثل وجبات الشقة)
    try:
        from modules.hotel.booking_service import (
            _recalc_payment_status,
            auto_cover_booking_wallets,
        )

        _recalc_payment_status(db, booking)
        auto_cover_booking_wallets(db, booking, user_id=user_id)
    except Exception:  # noqa: BLE001
        pass

    try:
        from modules.notifications.hotel_hooks import emit_laundry_order_charged

        emit_laundry_order_charged(
            db,
            booking,
            sale=sale,
            room_number=str(room.number or ""),
            guest_name=guest_name or booking.guest_name or "",
        )
    except Exception:  # noqa: BLE001
        pass

    try:
        from modules.session_activity.models import DOMAIN_LAUNDRY
        from modules.session_activity.service import log_session_event

        lines_snap = [
            {
                "item_id": int(cl.item_id),
                "option": cl.option,
                "quantity": str(cl.quantity),
                "express": bool(cl.express),
            }
            for cl in cart
        ]
        log_session_event(
            db,
            domain=DOMAIN_LAUNDRY,
            action="charge",
            summary_ar=(
                f"شحن مغسلة للشقة {room.number} — فاتورة #{sale.id} "
                f"({sale.total} د.ل)"
            ),
            shift_id=None,
            actor_user_id=user_id,
            actor_employee_id=actor_employee_id,
            actor_name=actor_name,
            entity_type="sale",
            entity_id=int(sale.id),
            after={"lines": lines_snap, "total": str(sale.total)},
            meta={
                "sale_id": int(sale.id),
                "room_id": int(room.id),
                "booking_id": int(booking.id),
                "room_number": str(room.number or ""),
            },
        )
    except Exception:  # noqa: BLE001
        pass

    return sale


def laundry_items_for_pos(db: Session) -> list[dict]:
    """بيانات شبكة المغسلة للواجهة."""
    rows = []
    for item in list_laundry_items(db, only_active=True):
        options = item_enabled_options(item)
        if not options:
            continue
        rows.append(
            {
                "id": item.id,
                "name_ar": item.name_ar,
                "icon_url": laundry_icon_public_url(item.icon_filename),
                "options": [
                    {
                        "key": o["key"],
                        "label": o["label"],
                        "price": str(o["price"]),
                        "express_price": (
                            str(o["express_price"])
                            if o.get("express_price") is not None
                            else None
                        ),
                        "express_available": bool(o.get("express_available")),
                    }
                    for o in options
                ],
            }
        )
    return rows


@dataclass
class LaundryOrderRow:
    service_id: int
    sale_id: int | None
    booking_id: int
    room_number: str
    guest_name: str
    title: str
    amount: Decimal
    pieces: Decimal
    status: str
    status_label: str
    created_at: object | None
    line_labels: list[str]


def _normalize_laundry_status(raw: str | None) -> str:
    key = (raw or "").strip().upper()
    if key in LAUNDRY_STATUSES:
        return key
    return LAUNDRY_STATUS_RECEIVED


def list_laundry_orders(
    db: Session,
    *,
    status: str | None = None,
    limit: int = 80,
) -> list[LaundryOrderRow]:
    """طلبات المغسلة السابقة مع حالة التنفيذ."""
    from sqlalchemy import or_

    from modules.hotel.booking_models import HotelBooking, HotelBookingService
    from modules.hotel.models import HotelRoom
    from modules.sales.models import Sale

    want = _normalize_laundry_status(status) if status else None
    svc_rows = list(
        db.scalars(
            select(HotelBookingService)
            .where(
                or_(
                    HotelBookingService.service_code == "LAUNDRY",
                    HotelBookingService.name_ar.ilike("%مغسلة%"),
                )
            )
            .order_by(
                HotelBookingService.created_at.desc(),
                HotelBookingService.id.desc(),
            )
            .limit(max(1, min(int(limit or 80), 200)))
        ).all()
    )
    out: list[LaundryOrderRow] = []
    for svc in svc_rows:
        st = _normalize_laundry_status(getattr(svc, "laundry_status", None))
        if want is not None and st != want:
            continue
        booking = db.get(HotelBooking, int(svc.booking_id))
        room_number = "—"
        guest_name = "—"
        if booking is not None:
            guest_name = (booking.guest_name or "").strip() or "—"
            if booking.room_id:
                room = db.get(HotelRoom, int(booking.room_id))
                if room is not None:
                    room_number = str(room.number or "—")
        pieces = Decimal("0")
        line_labels: list[str] = []
        sale_id = getattr(svc, "sale_id", None)
        if sale_id:
            sale = db.get(Sale, int(sale_id))
            if sale is not None:
                for ln in sale.lines or []:
                    qty = Decimal(str(ln.quantity or 0))
                    pieces += qty
                    pname = ""
                    try:
                        pname = (ln.product.name_ar if ln.product else "") or ""
                    except Exception:
                        pname = ""
                    note = (ln.line_note or "").strip()
                    label = pname.replace("مغسلة — ", "").strip() or "صنف"
                    if note:
                        label = f"{label} ({note})"
                    line_labels.append(f"{label} × {qty.normalize()}")
        if pieces <= 0:
            pieces = Decimal(str(svc.quantity or 1))
        out.append(
            LaundryOrderRow(
                service_id=int(svc.id),
                sale_id=int(sale_id) if sale_id else None,
                booking_id=int(svc.booking_id),
                room_number=room_number,
                guest_name=guest_name,
                title=(svc.name_ar or "طلب مغسلة").strip(),
                amount=Decimal(str(svc.line_total or 0)).quantize(Decimal("0.001")),
                pieces=pieces.quantize(Decimal("0.0001")),
                status=st,
                status_label=LAUNDRY_STATUS_LABELS.get(st, st),
                created_at=svc.created_at,
                line_labels=line_labels,
            )
        )
    return out


def laundry_status_counts(db: Session) -> dict[str, int]:
    counts = {s: 0 for s in LAUNDRY_STATUSES}
    for row in list_laundry_orders(db, status=None, limit=200):
        counts[row.status] = counts.get(row.status, 0) + 1
    return counts


def set_laundry_order_status(
    db: Session,
    service_id: int,
    *,
    status: str,
) -> HotelBookingService:
    from modules.hotel.booking_models import HotelBookingService

    svc = db.get(HotelBookingService, int(service_id))
    if svc is None:
        raise LaundryError("طلب المغسلة غير موجود.")
    code = (getattr(svc, "service_code", None) or "").upper()
    name = (svc.name_ar or "")
    if code != "LAUNDRY" and "مغسلة" not in name:
        raise LaundryError("هذا البند ليس طلب مغسلة.")
    st = (status or "").strip().upper()
    if st not in LAUNDRY_STATUSES:
        raise LaundryError("حالة الطلب غير صالحة.")
    prev = _normalize_laundry_status(getattr(svc, "laundry_status", None))
    svc.laundry_status = st
    db.flush()
    from modules.hotel.supply_service import apply_laundry_status_stock

    apply_laundry_status_stock(db, int(svc.id), previous=prev, current=st)

    # رسالة للنزيل عند كل تغيير فعلي للحالة (ذهابًا أو رجوعًا)
    if st != prev:
        from modules.hotel.booking_models import HotelBooking
        from modules.hotel.models import HotelRoom

        booking = db.get(HotelBooking, int(svc.booking_id))
        if booking is not None:
            room_number = ""
            if booking.room_id:
                room = db.get(HotelRoom, int(booking.room_id))
                if room is not None:
                    room_number = str(room.number or "")
            try:
                from modules.notifications.hotel_hooks import emit_laundry_order_status

                emit_laundry_order_status(
                    db,
                    booking,
                    service_id=int(svc.id),
                    status=st,
                    room_number=room_number,
                    guest_name=(booking.guest_name or "").strip(),
                )
            except Exception:  # noqa: BLE001
                pass
    return svc

def _require_laundry_service(db: Session, service_id: int):
    from modules.hotel.booking_models import HotelBookingService

    svc = db.get(HotelBookingService, int(service_id))
    if svc is None:
        raise LaundryError("طلب المغسلة غير موجود.")
    code = (getattr(svc, "service_code", None) or "").strip().upper()
    name = (svc.name_ar or "")
    if code != "LAUNDRY" and "مغسلة" not in name:
        raise LaundryError("هذا البند ليس طلب مغسلة.")
    return svc


def _sale_payments_total(db: Session, sale_id: int) -> Decimal:
    from modules.payments.models import SalePayment

    total = Decimal("0")
    for row in db.scalars(
        select(SalePayment).where(SalePayment.sale_id == int(sale_id))
    ).all():
        total += Decimal(str(row.amount or 0))
    return total.quantize(Decimal("0.001"))


def _assert_laundry_sale_editable(db: Session, sale: Sale) -> None:
    if sale is None:
        raise LaundryError("فاتورة المغسلة غير موجودة.")
    if sale.status == SaleStatus.CANCELLED:
        raise LaundryError("الفاتورة ملغاة مسبقاً.")
    if sale.status != SaleStatus.COMPLETED:
        raise LaundryError("لا يمكن تعديل فاتورة غير مكتملة.")
    paid = _sale_payments_total(db, int(sale.id))
    if paid > Decimal("0.0005"):
        raise LaundryError(
            "تم تحصيل جزء من هذه الفاتورة نقداً — راجع الاستقبال/الحجز قبل الحذف أو النقل."
        )


def _release_company_usage_for_service(db: Session, svc) -> None:
    """يُنقص حد استخدام الشركة إن وُجد عند حذف/نقل بند مغسلة."""
    company_amt = Decimal(str(getattr(svc, "company_amount", None) or 0))
    if company_amt <= Decimal("0.0005"):
        return
    try:
        from modules.hotel.company_agreement_service import get_booking_rule

        code = (getattr(svc, "service_code", None) or "LAUNDRY").strip().upper()
        rule = get_booking_rule(db, int(svc.booking_id), code)
        if rule is None:
            return
        used = Decimal(str(getattr(rule, "company_used_amount", None) or 0))
        rule.company_used_amount = max(Decimal("0"), used - company_amt).quantize(
            Decimal("0.001")
        )
        qty = Decimal(str(getattr(svc, "quantity", None) or 1))
        used_qty = Decimal(str(getattr(rule, "company_used_qty", None) or 0))
        rule.company_used_qty = max(Decimal("0"), used_qty - qty).quantize(
            Decimal("0.0001")
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass


def _recalc_booking_after_laundry_change(
    db: Session, booking_id: int, *, user_id: int | None = None
) -> None:
    from modules.hotel.booking_models import HotelBooking
    from modules.hotel.booking_service import (
        _recalc_payment_status,
        auto_cover_booking_wallets,
    )

    booking = db.get(HotelBooking, int(booking_id))
    if booking is None:
        return
    try:
        _recalc_payment_status(db, booking)
    except Exception:  # noqa: BLE001
        pass
    try:
        auto_cover_booking_wallets(db, booking, user_id=user_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.hotel.folio import clear_folio_cache

        clear_folio_cache(db)
    except Exception:  # noqa: BLE001
        pass
    try:
        from modules.hotel.booking_debts import sync_open_debts_with_folio

        sync_open_debts_with_folio(db, int(booking_id), user_id=user_id)
    except Exception:  # noqa: BLE001
        pass


def _annotate_room_charge_laundry(
    db: Session,
    sale_id: int,
    *,
    note: str,
    room_id: int | None = None,
    clear_booking: bool = False,
    booking_id: int | None = None,
) -> None:
    from modules.hotel.models import RoomCharge

    rc = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == int(sale_id)))
    if rc is None:
        return
    if room_id is not None:
        rc.room_id = int(room_id)
    if clear_booking:
        rc.booking_id = None
    elif booking_id is not None:
        rc.booking_id = int(booking_id)
    rc.is_settled = True
    tag = (note or "").strip()
    if tag:
        rc.note = ((rc.note or "").strip() + f" | {tag}").strip(" |")[:500]
    db.flush()


def void_laundry_invoice(
    db: Session,
    service_id: int,
    *,
    reason: str,
    user_id: int | None = None,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
) -> None:
    """حذف/إلغاء فاتورة مغسلة من حساب الشقة (خطأ اختيار شقة أو طلب خاطئ)."""
    reason_s = (reason or "").strip()
    if len(reason_s) < 3:
        raise LaundryError("أدخل سبب الحذف (3 أحرف على الأقل).")

    svc = _require_laundry_service(db, service_id)
    from modules.hotel.supply_service import restore_laundry_order_materials

    restore_laundry_order_materials(db, int(svc.id))
    booking_id = int(svc.booking_id)
    sale_id = getattr(svc, "sale_id", None)
    if not sale_id:
        raise LaundryError("لا توجد فاتورة مرتبطة بهذا الطلب.")

    sale = db.get(Sale, int(sale_id))
    _assert_laundry_sale_editable(db, sale)

    amount = Decimal(str(svc.line_total or sale.total or 0)).quantize(Decimal("0.001"))
    title = (svc.name_ar or f"فاتورة مغسلة #{sale_id}").strip()

    _release_company_usage_for_service(db, svc)
    db.delete(svc)
    db.flush()

    sale.status = SaleStatus.CANCELLED
    sale.booking_id = None
    db.flush()

    _annotate_room_charge_laundry(
        db,
        int(sale_id),
        note=f"حذف مغسلة: {reason_s}",
        clear_booking=True,
    )

    try:
        from modules.gl.reversal import reverse_by_idempotency_key

        reverse_by_idempotency_key(db, f"sale:completed:{int(sale_id)}")
        reverse_by_idempotency_key(db, f"sale:cogs:{int(sale_id)}")
    except Exception:  # noqa: BLE001
        pass

    _recalc_booking_after_laundry_change(db, booking_id, user_id=user_id)

    try:
        from modules.hotel.booking_models import HotelAuditLog

        db.add(
            HotelAuditLog(
                entity_type="booking",
                entity_id=booking_id,
                action="void_laundry",
                reason=f"حذف {title} ({amount} د.ل) — {reason_s}"[:500],
                user_id=user_id,
            )
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass

    try:
        from modules.session_activity.models import DOMAIN_LAUNDRY
        from modules.session_activity.service import log_session_event

        log_session_event(
            db,
            domain=DOMAIN_LAUNDRY,
            action="laundry_void",
            summary_ar=f"حذف {title} — {amount} د.ل — {reason_s}"[:400],
            actor_user_id=user_id,
            actor_employee_id=actor_employee_id,
            actor_name=actor_name,
            entity_type="sale",
            entity_id=int(sale_id),
            meta={"booking_id": booking_id, "sale_id": int(sale_id), "amount": str(amount)},
        )
    except Exception:  # noqa: BLE001
        pass


def transfer_laundry_invoice(
    db: Session,
    service_id: int,
    *,
    target_room_id: int,
    user_id: int | None = None,
    reason: str | None = None,
    actor_employee_id: int | None = None,
    actor_name: str | None = None,
):
    """نقل فاتورة مغسلة من شقة إلى شقة أخرى (مسكّنة)."""
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.company_agreement_service import allocate_charge
    from modules.hotel.models import HotelRoom

    svc = _require_laundry_service(db, service_id)
    source_booking_id = int(svc.booking_id)
    sale_id = getattr(svc, "sale_id", None)
    if not sale_id:
        raise LaundryError("لا توجد فاتورة مرتبطة بهذا الطلب.")

    sale = db.get(Sale, int(sale_id))
    _assert_laundry_sale_editable(db, sale)

    target_room = db.get(HotelRoom, int(target_room_id))
    if target_room is None or not target_room.is_active:
        raise LaundryError("الشقة الهدف غير موجودة أو غير نشطة.")

    target_booking = db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == int(target_room_id),
            HotelBooking.booking_status == BookingStatus.CHECKED_IN,
        )
        .order_by(HotelBooking.id.desc())
        .limit(1)
    )
    if target_booking is None:
        raise LaundryError("لا يوجد نزيل مسكّن في الشقة الهدف.")
    if int(target_booking.id) == source_booking_id:
        raise LaundryError("الشقة الهدف هي نفسها الشقة الحالية.")

    source_booking = db.get(HotelBooking, source_booking_id)
    source_room_no = "—"
    if source_booking and source_booking.room_id:
        src_room = db.get(HotelRoom, int(source_booking.room_id))
        if src_room is not None:
            source_room_no = str(src_room.number or "—")
    target_room_no = str(target_room.number or "—")

    amount = Decimal(str(svc.line_total or sale.total or 0)).quantize(Decimal("0.001"))
    reason_s = (reason or "").strip()
    move_note = f"نُقل من شقة {source_room_no} إلى {target_room_no}"
    if reason_s:
        move_note = f"{move_note} — {reason_s}"

    _release_company_usage_for_service(db, svc)

    split = allocate_charge(
        db,
        int(target_booking.id),
        amount=amount,
        service_code="LAUNDRY",
        quantity=Decimal(str(svc.quantity or 1)),
        name_ar=svc.name_ar or "مغسلة",
        consume_limit=True,
    )
    old_notes = (svc.notes or "").strip()
    new_notes = f"{old_notes} · {move_note}".strip(" ·") if old_notes else move_note
    # مهم: علاقة الحجز → services عليها cascade delete-orphan.
    # تغيير booking_id عبر الـ ORM يحذف البند كيتيم. نحدّث المفتاح عبر SQL.
    from sqlalchemy import update

    from modules.hotel.booking_models import HotelBookingService

    svc_id = int(svc.id)
    show_on_guest = bool(split.guest_amount > Decimal("0.0005"))
    db.execute(
        update(HotelBookingService)
        .where(HotelBookingService.id == svc_id)
        .values(
            booking_id=int(target_booking.id),
            company_amount=split.company_amount,
            guest_amount=split.guest_amount,
            folio_side=split.folio_side,
            charged_to_guest=show_on_guest,
            notes=new_notes,
        )
    )
    db.expire(svc)
    if source_booking is not None:
        try:
            db.expire(source_booking, ["services"])
        except Exception:  # noqa: BLE001
            pass
    try:
        db.expire(target_booking, ["services"])
    except Exception:  # noqa: BLE001
        pass
    db.flush()
    svc = db.get(HotelBookingService, svc_id)
    if svc is None:
        raise LaundryError("تعذّر نقل الطلب — اختفى البند بعد التحديث.")

    sale.booking_id = int(target_booking.id)
    db.flush()

    _annotate_room_charge_laundry(
        db,
        int(sale_id),
        note=move_note,
        room_id=int(target_room_id),
        booking_id=int(target_booking.id),
    )

    _recalc_booking_after_laundry_change(db, source_booking_id, user_id=user_id)
    _recalc_booking_after_laundry_change(db, int(target_booking.id), user_id=user_id)

    try:
        from modules.hotel.booking_models import HotelAuditLog

        db.add(
            HotelAuditLog(
                entity_type="booking",
                entity_id=source_booking_id,
                action="transfer_laundry_out",
                reason=f"{move_note} — فاتورة #{sale_id} ({amount} د.ل)"[:500],
                user_id=user_id,
            )
        )
        db.add(
            HotelAuditLog(
                entity_type="booking",
                entity_id=int(target_booking.id),
                action="transfer_laundry_in",
                reason=f"{move_note} — فاتورة #{sale_id} ({amount} د.ل)"[:500],
                user_id=user_id,
            )
        )
        db.flush()
    except Exception:  # noqa: BLE001
        pass

    try:
        from modules.session_activity.models import DOMAIN_LAUNDRY
        from modules.session_activity.service import log_session_event

        log_session_event(
            db,
            domain=DOMAIN_LAUNDRY,
            action="laundry_transfer",
            summary_ar=f"{move_note} — فاتورة #{sale_id} — {amount} د.ل"[:400],
            actor_user_id=user_id,
            actor_employee_id=actor_employee_id,
            actor_name=actor_name,
            entity_type="sale",
            entity_id=int(sale_id),
            meta={
                "booking_id": int(target_booking.id),
                "sale_id": int(sale_id),
                "room_id": int(target_room_id),
                "amount": str(amount),
            },
        )
    except Exception:  # noqa: BLE001
        pass

    return svc

"""تمييز وجبات الإفطار المشمولة (تكلفة فندق وليست على النزيل)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from modules.sales.models import Sale

# إعداد: إذا = 1 تُعامل فواتير الإفطار كتكلفة فندق (مشمولة)
# إذا = 0 تُعامل مثل باقي وجبات الشقة (على حساب النزيل)
BREAKFAST_INCLUDED_SETTING_KEY = "hotel_breakfast_included_enabled"

# كلمات في اسم الصنف أو الفئة تُعتبر إفطاراً مشمولاً
_BREAKFAST_TOKENS = (
    "افطار",
    "إفطار",
    "فطور",
    "breakfast",
)


def _norm(text: str | None) -> str:
    return (text or "").strip().lower().replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")


def text_looks_like_breakfast(text: str | None) -> bool:
    n = _norm(text)
    if not n:
        return False
    return any(tok in n for tok in (_norm(t) for t in _BREAKFAST_TOKENS))


def hotel_breakfast_included_enabled(db: Session) -> bool:
    """هل وضع «إفطار مشمول = تكلفة فندق» مفعّل من إعدادات الحجز؟"""
    cached = db.info.get("_hotel_breakfast_included_enabled")
    if isinstance(cached, bool):
        return cached
    from modules.settings.service import get_bool

    enabled = bool(get_bool(db, BREAKFAST_INCLUDED_SETTING_KEY, True))
    db.info["_hotel_breakfast_included_enabled"] = enabled
    return enabled


def product_is_hotel_breakfast(product) -> bool:
    """صنف إفطار مشمول: علم المنتج أو اسم/فئة تحتوي إفطار."""
    if product is None:
        return False
    if bool(getattr(product, "is_hotel_breakfast", False)):
        return True
    if text_looks_like_breakfast(getattr(product, "name_ar", None)):
        return True
    cat = getattr(product, "category", None)
    if cat is not None and text_looks_like_breakfast(getattr(cat, "name_ar", None)):
        return True
    return False


def sale_looks_like_hotel_breakfast(db: Session, sale: Sale | None) -> bool:
    """الفاتورة إفطار (كل أصنافها إفطار) — بغض النظر عن إعداد التفعيل."""
    if sale is None:
        return False
    sid = getattr(sale, "id", None)
    info = getattr(db, "info", None) if db is not None else None
    cache = info.setdefault("_breakfast_sale_cache", {}) if isinstance(info, dict) else None
    if cache is not None and sid is not None and int(sid) in cache:
        return bool(cache[int(sid)])
    lines = list(getattr(sale, "lines", None) or [])
    if not lines:
        note = getattr(sale, "notes", None) or getattr(sale, "note", None)
        result = text_looks_like_breakfast(str(note or ""))
    else:
        breakfast_lines = 0
        other_lines = 0
        for ln in lines:
            product = getattr(ln, "product", None)
            if product is None and getattr(ln, "product_id", None):
                from modules.catalog.models import Product

                product = db.get(Product, int(ln.product_id))
            if product_is_hotel_breakfast(product):
                breakfast_lines += 1
            else:
                snap = getattr(ln, "product_name", None) or getattr(ln, "name_ar", None)
                if text_looks_like_breakfast(snap):
                    breakfast_lines += 1
                else:
                    other_lines += 1
        result = breakfast_lines > 0 and other_lines == 0
    if cache is not None and sid is not None:
        cache[int(sid)] = result
    return result


def sale_is_hotel_breakfast(db: Session, sale: Sale | None) -> bool:
    """إفطار مشمول فعلياً (للتسمية والتسوية كتكلفة فندق) — يحترم إعداد الأدمن."""
    if not hotel_breakfast_included_enabled(db):
        return False
    return sale_looks_like_hotel_breakfast(db, sale)


_ZERO_MONEY = Decimal("0.000")


def invalidate_breakfast_sale_cache(db: Session | None, sale_id: int | None) -> None:
    if db is None or sale_id is None:
        return
    cache = db.info.get("_breakfast_sale_cache")
    if isinstance(cache, dict):
        cache.pop(int(sale_id), None)


def _line_product(db: Session, line):
    product = getattr(line, "product", None)
    if product is None and getattr(line, "product_id", None):
        from modules.catalog.models import Product

        product = db.get(Product, int(line.product_id))
    return product


def line_is_hotel_breakfast(db: Session, line) -> bool:
    """بند إفطار: علم الصنف أو الاسم/الفئة أو لقطة الاسم."""
    if line is None:
        return False
    product = _line_product(db, line)
    if product_is_hotel_breakfast(product):
        return True
    snap = getattr(line, "product_name", None) or getattr(line, "name_ar", None)
    return text_looks_like_breakfast(snap)


def sale_has_mixed_included_breakfast(db: Session, sale: Sale | None) -> bool:
    """فاتورة فيها إفطار مشمول ومعه أصناف أخرى، والإعداد مفعّل."""
    if sale is None or not hotel_breakfast_included_enabled(db):
        return False
    lines = list(getattr(sale, "lines", None) or [])
    if not lines:
        return False
    breakfast_n = 0
    other_n = 0
    for ln in lines:
        if line_is_hotel_breakfast(db, ln):
            breakfast_n += 1
        else:
            other_n += 1
    return breakfast_n > 0 and other_n > 0


def included_breakfast_cost_amount(db: Session, sale: Sale | None) -> Decimal:
    """تكلفة بنود الإفطار على فاتورة مختلطة (سعر الوحدة × الكمية)."""
    if not sale_has_mixed_included_breakfast(db, sale):
        return _ZERO_MONEY
    total = Decimal("0")
    for ln in list(getattr(sale, "lines", None) or []):
        if not line_is_hotel_breakfast(db, ln):
            continue
        qty = Decimal(str(getattr(ln, "quantity", 0) or 0))
        price = Decimal(str(getattr(ln, "unit_price", 0) or 0))
        total += (qty * price).quantize(Decimal("0.001"))
    return total.quantize(Decimal("0.001"))


def hotel_breakfast_cost_recorded(db: Session, sale_id: int | None) -> bool:
    """هل سُجّلت تكلفة إفطار فندق لهذه الفاتورة؟"""
    if not sale_id:
        return False
    from sqlalchemy.orm import undefer

    from modules.hotel.booking_models import HotelBookingService

    rows = db.scalars(
        select(HotelBookingService)
        .options(
            undefer(HotelBookingService.sale_id),
            undefer(HotelBookingService.charged_to_guest),
        )
        .where(HotelBookingService.sale_id == int(sale_id))
    ).all()
    for svc in rows:
        if bool(getattr(svc, "charged_to_guest", True)):
            continue
        note_txt = f"{svc.name_ar or ''} {svc.notes or ''}"
        if text_looks_like_breakfast(note_txt):
            return True
    return False


def pending_mixed_breakfast_cost(db: Session, sale: Sale | None) -> Decimal:
    """تكلفة إفطار فاتورة مختلطة لم تُسوَّ بعد كتكلفة فندق."""
    amt = included_breakfast_cost_amount(db, sale)
    if amt <= Decimal("0.0005"):
        return _ZERO_MONEY
    sid = getattr(sale, "id", None) if sale is not None else None
    if hotel_breakfast_cost_recorded(db, int(sid) if sid else None):
        return _ZERO_MONEY
    return amt


def pending_mixed_breakfast_costs_many(
    db: Session, sale_ids: list[int]
) -> dict[int, Decimal]:
    """تكلفة الإفطار المختلط لعدة فواتير دون تحميل كائن البيع."""
    ids = sorted({int(i) for i in sale_ids if i})
    out = {sid: _ZERO_MONEY for sid in ids}
    if not ids or not hotel_breakfast_included_enabled(db):
        return out
    from modules.catalog.models import Product, ProductCategory
    from modules.sales.models import SaleLine
    from sqlalchemy.orm import joinedload, load_only

    lines_by_sale: dict[int, list] = {sid: [] for sid in ids}
    for ln in db.scalars(
        select(SaleLine)
        .options(
            load_only(
                SaleLine.sale_id,
                SaleLine.product_id,
                SaleLine.quantity,
                SaleLine.unit_price,
            ),
            joinedload(SaleLine.product)
            .load_only(Product.name_ar, Product.is_hotel_breakfast)
            .joinedload(Product.category)
            .load_only(ProductCategory.name_ar),
        )
        .where(SaleLine.sale_id.in_(ids))
    ).unique():
        lines_by_sale.setdefault(int(ln.sale_id), []).append(ln)
    recorded = {
        sid for sid in ids if hotel_breakfast_cost_recorded(db, sid)
    }
    for sid, lines in lines_by_sale.items():
        if sid in recorded or not lines:
            continue
        breakfast_n = 0
        other_n = 0
        cost = Decimal("0")
        for ln in lines:
            if line_is_hotel_breakfast(db, ln):
                breakfast_n += 1
                qty = Decimal(str(ln.quantity or 0))
                price = Decimal(str(ln.unit_price or 0))
                cost += (qty * price).quantize(Decimal("0.001"))
            else:
                other_n += 1
        if breakfast_n > 0 and other_n > 0:
            out[sid] = cost.quantize(Decimal("0.001"))
    return out


def apply_included_breakfast_pricing(db: Session, sale: Sale | None) -> None:
    """الإفطار يبقى مجانياً على الفاتورة المختلطة؛ فاتورة الإفطار وحدها تحتفظ بتكلفتها."""
    if sale is None:
        return
    db.info.pop("_hotel_breakfast_included_enabled", None)
    invalidate_breakfast_sale_cache(db, getattr(sale, "id", None))
    lines = list(getattr(sale, "lines", None) or [])
    if not lines:
        return
    from modules.catalog.staff_consumption import (
        charged_line_total,
        product_is_staff_consumption,
    )

    mixed = sale_has_mixed_included_breakfast(db, sale)
    for ln in lines:
        if not line_is_hotel_breakfast(db, ln):
            continue
        product = _line_product(db, ln)
        if product_is_staff_consumption(product):
            ln.line_total = _ZERO_MONEY
            continue
        if mixed:
            ln.line_total = _ZERO_MONEY
        else:
            ln.line_total = charged_line_total(
                product,
                Decimal(str(ln.quantity or 0)),
                Decimal(str(ln.unit_price or 0)),
            )
    db.flush()


def list_open_breakfast_charge_ids(
    db: Session, *, room_id: int | None = None
) -> list[int]:
    """فواتير الإفطار المفتوحة القابلة للتسوية (مربوطة بحجز)."""
    from modules.hotel.service import settle_index_charges_by_room

    ids: list[int] = []
    for rid, rows in settle_index_charges_by_room(db).items():
        if room_id is not None and int(rid) != int(room_id):
            continue
        for ch in rows:
            if ch.is_breakfast and ch.can_settle:
                ids.append(int(ch.charge_id))
    return ids


def split_charges_by_breakfast(
    charges_by_room: dict[int, list],
) -> tuple[dict[int, list], dict[int, list], Decimal, Decimal]:
    """يفصل فواتير الإفطار عن وجبات النزيل المستحقة."""
    breakfast: dict[int, list] = {}
    guest: dict[int, list] = {}
    bf_total = Decimal("0")
    guest_total = Decimal("0")
    for rid, rows in (charges_by_room or {}).items():
        bf_rows: list = []
        g_rows: list = []
        for ch in rows or []:
            amt = Decimal(str(getattr(ch, "outstanding", 0) or 0))
            if bool(getattr(ch, "is_breakfast", False)):
                bf_rows.append(ch)
                bf_total += amt
            else:
                g_rows.append(ch)
                guest_total += amt
        key = int(rid)
        if bf_rows:
            breakfast[key] = bf_rows
        if g_rows:
            guest[key] = g_rows
    return (
        breakfast,
        guest,
        bf_total.quantize(Decimal("0.001")),
        guest_total.quantize(Decimal("0.001")),
    )


def resolve_settle_tab(
    raw: str | None,
    *,
    breakfast_count: int,
    guest_count: int,
    breakfast_enabled: bool,
) -> str:
    """يبويب التسوية: guest = مستحق النزيل، breakfast = تكلفة فندق."""
    tab = (raw or "").strip().lower()
    if not breakfast_enabled:
        return "guest"
    if tab in ("breakfast", "guest"):
        return tab
    if breakfast_count > 0 and guest_count <= 0:
        return "breakfast"
    return "guest"


@dataclass(frozen=True)
class BreakfastCostRow:
    sale_id: int
    room_number: str
    booking_ref: str | None
    guest_name: str | None
    amount: Decimal
    status: str  # pending | hotel_cost | on_guest
    at: datetime | None
    items_summary: str


def _day_bounds_utc(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, time.min, tzinfo=timezone.utc)
    end = datetime.combine(d, time.max, tzinfo=timezone.utc)
    return start, end


def _sale_items_summary(sale: Sale | None) -> str:
    if sale is None:
        return ""
    parts: list[str] = []
    for ln in list(getattr(sale, "lines", None) or []):
        name = (
            getattr(ln, "product_name", None)
            or getattr(getattr(ln, "product", None), "name_ar", None)
            or getattr(ln, "name_ar", None)
            or "صنف"
        )
        qty = getattr(ln, "qty", None) or getattr(ln, "quantity", None) or 1
        parts.append(f"{name} × {qty}")
    return " · ".join(parts[:6])


def _breakfast_text_sql_match(*columns):
    """شرط SQL لأسماء/ملاحظات الإفطار (متوافق مع SQLite وMariaDB)."""
    from sqlalchemy import or_

    clauses = []
    for col in columns:
        for tok in ("%افطار%", "%إفطار%", "%فطور%", "%breakfast%", "%تكلفة إفطار%"):
            clauses.append(col.like(tok))
    return or_(*clauses)


def _period_bounds(date_from: date | None, date_to: date | None) -> tuple[datetime | None, datetime | None]:
    """حدود الفترة حسب تقويم المتجر المحلي (ليبيا) ثم UTC للاستعلام."""
    from app.datetime_local import local_day_start_utc

    start = local_day_start_utc(date_from) if date_from is not None else None
    if date_to is None:
        end = None
    else:
        # نهاية اليوم المحلي = بداية اليوم التالي
        from datetime import timedelta

        end = local_day_start_utc(date_to + timedelta(days=1))
    return start, end


def list_breakfast_cost_rows(
    db: Session,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 2000,
    status: str | None = None,
) -> tuple[list[BreakfastCostRow], Decimal, Decimal]:
    """يجمع فواتير الإفطار (تكلفة فندق مسجّلة + معلّقة).

    يعيد (الصفوف، إجمالي تكلفة الفندق المسجّلة، إجمالي معلّق).
    ``status``: all | hotel_cost | pending
    """
    from modules.hotel.booking_models import HotelBooking, HotelBookingService
    from modules.hotel.models import RoomCharge
    from modules.refunds.service import sale_outstanding_total

    want = (status or "all").strip().lower()
    if want not in ("all", "hotel_cost", "pending"):
        want = "all"

    rows: list[BreakfastCostRow] = []
    hotel_cost_total = Decimal("0")
    pending_total = Decimal("0")
    hotel_sale_ids: set[int] = set()
    start, end = _period_bounds(date_from, date_to)

    # 1) خدمات حجز مسجّلة كتكلفة فندق (بعد تسوية إفطار)
    if want in ("all", "hotel_cost"):
        svc_q = (
            select(HotelBookingService)
            .options(
                joinedload(HotelBookingService.booking).joinedload(HotelBooking.room)
            )
            .where(HotelBookingService.charged_to_guest.is_(False))
            .where(
                _breakfast_text_sql_match(
                    HotelBookingService.name_ar,
                    HotelBookingService.notes,
                )
            )
            .order_by(HotelBookingService.created_at.desc())
            .limit(limit)
        )
        if start is not None:
            svc_q = svc_q.where(HotelBookingService.created_at >= start)
        if end is not None:
            svc_q = svc_q.where(HotelBookingService.created_at < end)

        for svc in db.scalars(svc_q).unique().all():
            sale = None
            if svc.sale_id:
                sale = db.get(Sale, int(svc.sale_id))
            note_txt = f"{svc.name_ar or ''} {svc.notes or ''}"
            if not text_looks_like_breakfast(note_txt):
                # حماية إضافية إن مرّ شرط SQL بشكل واسع
                if sale is None or not sale_looks_like_hotel_breakfast(db, sale):
                    continue
            booking = svc.booking
            room = getattr(booking, "room", None) if booking else None
            amt = Decimal(str(svc.line_total or 0)).quantize(Decimal("0.001"))
            if amt <= 0 and svc.unit_price is not None:
                qty = Decimal(str(svc.quantity or 1))
                amt = (Decimal(str(svc.unit_price)) * qty).quantize(Decimal("0.001"))
            hotel_cost_total += amt
            sid = int(svc.sale_id or 0)
            if sid:
                hotel_sale_ids.add(sid)
            rows.append(
                BreakfastCostRow(
                    sale_id=sid,
                    room_number=str(getattr(room, "number", "") or "—"),
                    booking_ref=getattr(booking, "reference", None) if booking else None,
                    guest_name=getattr(booking, "guest_name", None) if booking else None,
                    amount=amt,
                    status="hotel_cost",
                    at=svc.created_at,
                    items_summary=_sale_items_summary(sale) or (svc.name_ar or ""),
                )
            )

    # 2) فواتير شقة معلّقة تبدو إفطاراً (لم تُسوَّ كتكلفة بعد)
    if want in ("all", "pending"):
        open_q = (
            select(RoomCharge)
            .options(
                joinedload(RoomCharge.sale).joinedload(Sale.lines),
                joinedload(RoomCharge.room),
            )
            .where(RoomCharge.is_settled.is_(False))
            .order_by(RoomCharge.created_at.desc())
            .limit(limit)
        )
        if start is not None:
            open_q = open_q.where(RoomCharge.created_at >= start)
        if end is not None:
            open_q = open_q.where(RoomCharge.created_at < end)

        for rc in db.scalars(open_q).unique().all():
            sale = rc.sale or db.get(Sale, int(rc.sale_id))
            mixed_cost = pending_mixed_breakfast_cost(db, sale)
            looks_bf = sale_looks_like_hotel_breakfast(db, sale)
            if not looks_bf and mixed_cost <= Decimal("0.0005"):
                continue
            sid = int(sale.id)
            # لا تُظهر كمعلّق إن سُجّلت بالفعل كتكلفة فندق
            if sid in hotel_sale_ids:
                continue
            if looks_bf:
                due = sale_outstanding_total(db, sid).quantize(Decimal("0.001"))
            else:
                due = mixed_cost
            if due <= Decimal("0.0005"):
                continue
            pending_total += due
            room = rc.room
            booking = db.get(HotelBooking, int(rc.booking_id)) if rc.booking_id else None
            rows.append(
                BreakfastCostRow(
                    sale_id=sid,
                    room_number=str(getattr(room, "number", "") or "—"),
                    booking_ref=getattr(booking, "reference", None) if booking else None,
                    guest_name=(
                        rc.guest_name_snapshot
                        or (getattr(booking, "guest_name", None) if booking else None)
                    ),
                    amount=due,
                    status="pending",
                    at=rc.created_at,
                    items_summary=_sale_items_summary(sale),
                )
            )

    # تكلفة الفندق أولاً ثم المعلّق — أوضح للمحاسبة
    def _sort_key(r: BreakfastCostRow):
        rank = 0 if r.status == "hotel_cost" else 1
        at = r.at or datetime.min.replace(tzinfo=timezone.utc)
        return (rank, -at.timestamp() if at.tzinfo else -at.replace(tzinfo=timezone.utc).timestamp())

    rows.sort(key=_sort_key)
    return rows[:limit], hotel_cost_total.quantize(Decimal("0.001")), pending_total.quantize(
        Decimal("0.001")
    )

"""لوحة توفر الشقق — حالة اليوم لكل شقة."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from modules.hotel.availability import (
    UNAVAILABLE_ROOM_STATUSES,
    build_room_availability_index,
    next_blocking_booking,
    open_booking_on_date,
    room_rentability_on_date,
)
from modules.hotel.booking_models import (
    BookingSource,
    BookingStatus,
    HotelBooking,
    HotelProperty,
    HotelRoomType,
    RoomPhysicalStatus,
)
from modules.hotel.models import HotelRoom


def _linked_customer_wallet_credit(db: Session, booking: HotelBooking) -> Decimal:
    """أعلى رصيد محفظة بين العميل/الشركة المرتبطين بالحجز (للعرض على الكرت)."""
    from modules.customers.models import Customer

    best = Decimal("0")
    for cid in (
        getattr(booking, "company_customer_id", None),
        getattr(booking, "customer_id", None),
    ):
        if not cid:
            continue
        cust = db.get(Customer, int(cid))
        if cust is None:
            continue
        bal = Decimal(str(cust.wallet_balance or 0)).quantize(Decimal("0.001"))
        if bal > best:
            best = bal
    return best


def _booking_guests_loaded(booking: HotelBooking) -> bool:
    """True إذا علاقة guests محمّلة مسبقاً (تجنّب N+1 على لوحة الشقق)."""
    try:
        from sqlalchemy import inspect as sa_inspect

        return "guests" not in sa_inspect(booking).unloaded
    except Exception:  # noqa: BLE001
        return False


def booking_occupants_count(
    booking: HotelBooking | None,
    *,
    db: Session | None = None,
) -> int:
    """عدد النزلاء في الحجز (للإظهار على كرت الشقة).

    الأولوية: صفوف نزلاء الحجز (`hotel_booking_guests`)، ثم بالغون + أطفال.
    """
    if booking is None:
        return 0
    # فضّل العلاقة المحمّلة — لوحة الشقق تُحمّل الضيوف دفعة واحدة
    if _booking_guests_loaded(booking):
        guests = list(getattr(booking, "guests", None) or [])
        named = sum(
            1 for g in guests if (getattr(g, "full_name", None) or "").strip()
        )
        if named > 0:
            return named
    elif db is not None and getattr(booking, "id", None) is not None:
        from modules.hotel.booking_models import HotelBookingGuest
        from sqlalchemy import func

        named = int(
            db.scalar(
                select(func.count())
                .select_from(HotelBookingGuest)
                .where(
                    HotelBookingGuest.booking_id == int(booking.id),
                    HotelBookingGuest.full_name.isnot(None),
                    HotelBookingGuest.full_name != "",
                )
            )
            or 0
        )
        if named > 0:
            return named
    guests = list(getattr(booking, "guests", None) or [])
    named = sum(
        1 for g in guests if (getattr(g, "full_name", None) or "").strip()
    )
    if named > 0:
        return named
    adults = max(0, int(getattr(booking, "adults", 0) or 0))
    children = max(0, int(getattr(booking, "children", 0) or 0))
    total = adults + children
    if total > 0:
        return total
    if (getattr(booking, "guest_name", None) or "").strip():
        return 1
    return 0


def first_resident_contact(
    booking: HotelBooking | None,
    *,
    db: Session | None = None,
) -> tuple[str, str]:
    """(اسم النزيل الأول، الهاتف) من جداول الحجز — ثم guest_name المخزّن إن لم يُسجَّل نزيل."""
    if booking is None:
        return "", ""
    name = ""
    phone = ""
    if _booking_guests_loaded(booking):
        guests = sorted(
            list(getattr(booking, "guests", None) or []),
            key=lambda g: (not bool(getattr(g, "is_primary", False)), int(getattr(g, "id", 0) or 0)),
        )
        if guests:
            name = (getattr(guests[0], "full_name", None) or "").strip()
            phone = (getattr(guests[0], "phone", None) or "").strip()
    elif db is not None and getattr(booking, "id", None) is not None:
        from modules.hotel.booking_models import HotelBookingGuest

        row = db.scalar(
            select(HotelBookingGuest)
            .where(HotelBookingGuest.booking_id == int(booking.id))
            .order_by(
                HotelBookingGuest.is_primary.desc(),
                HotelBookingGuest.id.asc(),
            )
            .limit(1)
        )
        if row is not None:
            name = (getattr(row, "full_name", None) or "").strip()
            phone = (getattr(row, "phone", None) or "").strip()
    if not name or not phone:
        try:
            from modules.hotel.booking_service import primary_staying_guest_contact

            g_name, g_phone = primary_staying_guest_contact(booking)
            if not name and g_name:
                guests = list(getattr(booking, "guests", None) or [])
                if _booking_guests_loaded(booking):
                    if any(
                        (getattr(g, "full_name", None) or "").strip() == g_name.strip()
                        for g in guests
                    ):
                        name = g_name.strip()
                elif db is not None and getattr(booking, "id", None) is not None:
                    from modules.hotel.booking_models import HotelBookingGuest

                    match = db.scalar(
                        select(HotelBookingGuest.id)
                        .where(
                            HotelBookingGuest.booking_id == int(booking.id),
                            HotelBookingGuest.full_name == g_name,
                        )
                        .limit(1)
                    )
                    if match is not None:
                        name = g_name.strip()
            if not phone:
                phone = (g_phone or "").strip()
        except Exception:  # noqa: BLE001
            pass
    if not name:
        name = (getattr(booking, "guest_name", None) or "").strip()
    if not phone:
        phone = (getattr(booking, "guest_phone", None) or "").strip()
    return name, phone


@dataclass(frozen=True)
class RoomDashboardCard:
    room_id: int
    display_name: str
    number: str
    floor: str | None
    property_name: str
    nightly_price: Decimal
    capacity_adults: int
    capacity_children: int
    is_available: bool
    status_label: str
    status_key: str
    status_detail: str | None
    guest_name: str | None
    booking_id: int | None
    check_in: date | None
    check_out: date | None
    image_url: str | None
    is_active: bool
    room_type_name: str | None
    rooms_count: int = 1
    beds_count: int = 1
    double_beds_count: int = 1
    single_beds_count: int = 0
    allows_infant: bool = False
    balance_due: Decimal = Decimal("0")
    #: رصيد لصالح النزيل: فائض فوليو الحجز و/أو محفظة الزبون — إجمالي فقط على الكرت
    amount_credit: Decimal = Decimal("0")
    debt_stay: Decimal = Decimal("0")
    debt_laundry: Decimal = Decimal("0")
    debt_restaurant: Decimal = Decimal("0")
    debt_watch: bool = False
    #: unpaid | partial | paid | "" — شارة حالة السداد على الكرت
    pay_status: str = ""
    pay_label: str = ""
    checkout_today: bool = False
    is_overstay: bool = False
    #: تمديد إقامة (check_out بعد المخطط/المجدول)
    is_extended: bool = False
    upcoming_booking_id: int | None = None
    upcoming_check_in: date | None = None
    upcoming_check_out: date | None = None
    upcoming_guest_name: str | None = None
    #: تاريخ أول ليلة يمكن تأجيرها بعد الإشغال الحالي (للعرض في «متاحة»)
    rentable_from: date | None = None
    #: تُدرج في عرض «المتاحة» حتى لو مشغولة الآن إن وُجدت نافذة تأجير
    list_in_available: bool = False
    #: هاتف النزيل الأول
    guest_phone: str | None = None
    #: اسم الشركة إن كان الحجز لشركة (يُعرض بجانب/تحت اسم النزيل)
    company_name: str | None = None
    #: عدد النزلاء (من صفوف نزلاء الحجز)
    guests_count: int = 0
    adults: int = 0
    children: int = 0
    check_in_time: str | None = None
    check_out_time: str | None = None


def booking_company_display_name(booking) -> str | None:
    """اسم الشركة للعرض على كرت الشقة — فقط إن الحجز تابع لشركة."""
    if booking is None:
        return None
    from modules.hotel.booking_models import GuestType

    gt = getattr(booking, "guest_type", None)
    is_company = gt == GuestType.COMPANY or (
        getattr(gt, "value", None) == GuestType.COMPANY.value
    )
    cn = (getattr(booking, "company_name", None) or "").strip()
    if not is_company and not cn:
        return None
    if not cn and is_company:
        # fallback: display_name / guest_name قد يكون اسم الشركة
        cn = (getattr(booking, "display_name", None) or "").strip()
        if not cn:
            cn = (getattr(booking, "guest_name", None) or "").strip()
    return cn or None


@dataclass(frozen=True)
class DebtAlertRow:
    room_id: int | None
    room_label: str
    booking_id: int | None
    guest_name: str | None
    amount: Decimal
    category: str
    category_label: str


@dataclass(frozen=True)
class FrontDeskSummary:
    available: int
    occupied: int
    reserved: int
    dirty: int
    maintenance: int
    checkout_due: int
    arrivals_today: int
    online_requests: int
    debt_stay_total: Decimal
    debt_laundry_total: Decimal
    debt_restaurant_total: Decimal
    debt_grand_total: Decimal
    debt_stay_rooms: int
    debt_laundry_rooms: int
    debt_restaurant_rooms: int
    checkout_list: list
    arrivals_list: list
    online_list: list
    debt_alerts: list[DebtAlertRow]
    #: إجمالي عدد النزلاء في الشقق المشغولة/المحجوزة
    guests_total: int = 0
    guests_rooms: int = 0


_STATUS_LABELS: dict[RoomPhysicalStatus, str] = {
    RoomPhysicalStatus.MAINTENANCE: "غير متاحة — صيانة",
    RoomPhysicalStatus.OUT_OF_SERVICE: "خارج الخدمة",
    RoomPhysicalStatus.BLOCKED: "محجوبة",
    RoomPhysicalStatus.DIRTY: "للتنظيف",
    RoomPhysicalStatus.CLEANING: "قيد التنظيف",
    RoomPhysicalStatus.OCCUPIED: "مشغولة",
    RoomPhysicalStatus.RESERVED: "محجوزة",
}


def _rentable_window(
    *,
    day: date,
    key: str,
    booking: HotelBooking | None,
    upcoming: HotelBooking | None,
) -> tuple[date | None, bool]:
    """أول ليلة قابلة للتأجير + هل للشقة نافذة تأجير مستقبلية.

    يُرجع True للشقق المتاحة الآن، أو للمشغولة/للتنظيف إن وُجد حجز مؤكد قادم
    وبعد المغادرة ليلة واحدة على الأقل قبله (تلميح على الخريطة الكاملة فقط).
    فلتر بطاقة «المتاحة» يعرض status_key=available فقط.
    """
    if key == "available":
        return day, True
    if key not in ("occupied", "dirty", "cleaning", "overstay", "await_pay", "extended"):
        return None, False
    if upcoming is None:
        return None, False
    free_from: date | None = None
    if booking is not None and getattr(booking, "check_out", None):
        free_from = booking.check_out
    elif key in ("dirty", "cleaning"):
        free_from = day
    if free_from is None:
        return None, False
    if free_from < day:
        free_from = day
    # لا نافذة إن بدأ المؤكد في يوم المغادرة أو قبله (مثل 202: مغادرة وتأكيد نفس اليوم)
    if upcoming.check_in <= free_from:
        return free_from, False
    return free_from, True


def maintenance_notes_for_rooms(db: Session, room_ids: list[int]) -> dict[int, str]:
    """آخر سبب صيانة مسجّل لكل شقة."""
    if not room_ids:
        return {}
    from modules.hotel.booking_models import HotelRoomStatusLog

    rows = list(
        db.scalars(
            select(HotelRoomStatusLog)
            .where(
                HotelRoomStatusLog.room_id.in_(room_ids),
                HotelRoomStatusLog.to_status == RoomPhysicalStatus.MAINTENANCE.value,
            )
            .order_by(HotelRoomStatusLog.room_id.asc(), HotelRoomStatusLog.created_at.desc())
        ).all()
    )
    out: dict[int, str] = {}
    for row in rows:
        rid = int(row.room_id)
        if rid in out:
            continue
        note = (row.note or "").strip()
        if note:
            out[rid] = note
    return out


def room_display_name(room: HotelRoom) -> str:
    """اسم عرض الشقة — العقار شقق فقط (لا نُظهر «غرفة»)."""
    import re

    num = (getattr(room, "number", None) or "").strip()
    name = (getattr(room, "name_ar", None) or "").strip()
    if name:
        # «شقة 104» / «شقة 104» = مجرد تكرار الرقم → نُهمل الاسم
        m = re.match(r"^(?:غرفة|شقة)\s*(.+)$", name)
        if m and m.group(1).strip() == num:
            name = ""
        elif name == num:
            name = ""
        elif name.startswith("شقة"):
            # وحدة بأسهم اسم مخصص بدأ بـ «غرفة» → أعرضه كشقة
            rest = name[len("شقة") :].strip()
            name = f"شقة {rest}" if rest else ""
    if name:
        return name
    if num:
        if num.startswith("شقة") or num.upper().startswith("VIP"):
            return num
        return f"شقة {num}"
    return "شقة"


def _nightly_price_for_room(db: Session, room: HotelRoom, day: date) -> Decimal:
    override = getattr(room, "nightly_price", None)
    if override is not None and Decimal(str(override)) > 0:
        return Decimal(str(override)).quantize(Decimal("0.001"))
    if room.room_type_id:
        from modules.hotel.pricing import nightly_rate_for_date

        return nightly_rate_for_date(db, room_type_id=room.room_type_id, night=day)
    return Decimal("0")


def room_availability_for_date(
    db: Session, room: HotelRoom, day: date
) -> tuple[bool, str, str, HotelBooking | None]:
    avail, label, key, booking, _upcoming = room_rentability_on_date(db, room, day)
    return avail, label, key, booking


def build_room_dashboard(
    db: Session,
    *,
    day: date | None = None,
    property_id: int = 1,
    with_pay_summaries: bool = True,
) -> tuple[list[RoomDashboardCard], dict[str, int]]:
    day = day or date.today()
    prop = db.get(HotelProperty, property_id)
    property_name = (prop.name_ar if prop else "") or "العقار"

    from sqlalchemy.orm import selectinload

    from sqlalchemy.orm import noload

    rooms = list(
        db.scalars(
            select(HotelRoom)
            .options(
                noload(HotelRoom.media_items),
                selectinload(HotelRoom.room_type).noload(HotelRoomType.rooms),
            )
            .where(HotelRoom.property_id == property_id)
            .order_by(HotelRoom.is_active.desc(), HotelRoom.floor, HotelRoom.number)
        ).all()
    )

    from modules.hotel.uploads import room_image_public_url

    # حمّل حجوزات اللوحة + النزلاء دفعة واحدة — يقلّل N+1 على كروت الشقق
    dashboard_bookings = list(
        db.scalars(
            select(HotelBooking)
            .options(
                selectinload(HotelBooking.guests),
                noload(HotelBooking.services),
                noload(HotelBooking.payments),
                noload(HotelBooking.debts),
                noload(HotelBooking.room_assignments),
            )
            .where(
                HotelBooking.property_id == property_id,
                HotelBooking.booking_status.in_(
                    (
                        BookingStatus.CHECKED_IN,
                        BookingStatus.CONFIRMED,
                        BookingStatus.PENDING,
                    )
                ),
            )
        )
        .unique()
        .all()
    )
    bookings_by_id = {int(b.id): b for b in dashboard_bookings}
    avail_index = build_room_availability_index(dashboard_bookings, day=day)

    maint_ids = [
        r.id for r in rooms if r.physical_status == RoomPhysicalStatus.MAINTENANCE
    ]
    maint_notes = maintenance_notes_for_rooms(db, maint_ids)

    # صفحة إعداد الشقق لا تعرض المستحق؛ بناء الفاتورة لكل إقامة يبقي الصفحة عشرات الثواني.
    pay_by_booking: dict = {}
    if with_pay_summaries:
        from modules.hotel.booking_debts import bookings_list_pay_summaries

        active_booking_ids = [
            int(i)
            for i in db.scalars(
                select(HotelBooking.id).where(
                    HotelBooking.property_id == property_id,
                    HotelBooking.booking_status.in_(
                        (
                            BookingStatus.CHECKED_IN,
                            BookingStatus.CONFIRMED,
                            BookingStatus.PENDING,
                        )
                    ),
                    or_(
                        HotelBooking.booking_status == BookingStatus.CHECKED_IN,
                        and_(
                            HotelBooking.check_in <= day,
                            HotelBooking.check_out > day,
                        ),
                    ),
                )
            ).all()
            if i is not None
        ]
        pay_by_booking = bookings_list_pay_summaries(db, active_booking_ids)

    cards: list[RoomDashboardCard] = []
    counts = {
        "available": 0,
        "occupied": 0,
        "reserved": 0,
        "dirty": 0,
        "maintenance": 0,
        "other": 0,
        "inactive": 0,
    }

    for room in rooms:
        avail, label, key, booking, upcoming = room_rentability_on_date(
            db, room, day, index=avail_index
        )
        if booking is not None:
            booking = bookings_by_id.get(int(booking.id), booking)
        if upcoming is not None:
            upcoming = bookings_by_id.get(int(upcoming.id), upcoming)
        status_detail = None
        upcoming_booking_id = None
        upcoming_check_in = None
        upcoming_check_out = None
        upcoming_guest_name = None
        if key == "maintenance":
            status_detail = maint_notes.get(room.id)
            if status_detail:
                label = f"غير متاحة — صيانة ({status_detail})"
        elif upcoming is not None:
            upcoming_booking_id = upcoming.id
            upcoming_check_in = upcoming.check_in
            upcoming_check_out = upcoming.check_out
            upcoming_guest_name = (upcoming.guest_name or "").strip() or None
            if avail:
                status_detail = (
                    f"حجز قادم {upcoming.check_in.strftime('%Y-%m-%d')}"
                    + (
                        f" → {upcoming.check_out.strftime('%Y-%m-%d')}"
                        if upcoming.check_out
                        else ""
                    )
                    + (f" — {upcoming_guest_name}" if upcoming_guest_name else "")
                )

        # اربط الكرت بالحجز الفعلي: معلّق اليوم، أو مسكن حتى يوم المغادرة
        if booking is None and key not in (
            "maintenance",
            "blocked",
            "dirty",
            "cleaning",
            "inactive",
        ):
            open_b = open_booking_on_date(db, room.id, day, index=avail_index)
            if open_b is not None:
                open_b = bookings_by_id.get(int(open_b.id), open_b)
            if open_b is None and upcoming is not None and upcoming.check_in == day:
                open_b = upcoming
            if open_b is not None:
                booking = open_b
                if open_b.booking_status == BookingStatus.CHECKED_IN:
                    avail, label, key = False, "مشغولة", "occupied"
                else:
                    avail, label, key = False, "محجوزة", "reserved"
                if upcoming is not None and upcoming.id == open_b.id:
                    upcoming = None
                    upcoming_booking_id = None
                    upcoming_check_in = None
                    upcoming_check_out = None
                    upcoming_guest_name = None
                    status_detail = None
                elif upcoming is None and booking is not None:
                    after = day
                    if getattr(booking, "check_out", None):
                        after = booking.check_out - timedelta(days=1)
                    upcoming = next_blocking_booking(
                        db, room.id, after_day=after, index=avail_index
                    )
                    if upcoming is not None and int(upcoming.id) == int(booking.id):
                        upcoming = next_blocking_booking(
                            db,
                            room.id,
                            after_day=upcoming.check_in,
                            index=avail_index,
                        )
                    if upcoming is not None:
                        upcoming_booking_id = upcoming.id
                        upcoming_check_in = upcoming.check_in
                        upcoming_check_out = upcoming.check_out
                        upcoming_guest_name = (upcoming.guest_name or "").strip() or None
        rt = room.room_type
        guest = None
        guest_phone = None
        company_name = None
        booking_id = None
        check_in = None
        check_out = None
        check_in_time = None
        check_out_time = None
        guests_count = 0
        adults_n = 0
        children_n = 0
        if booking:
            g_name, g_phone = first_resident_contact(booking, db=db)
            guest = g_name or None
            guest_phone = g_phone or None
            company_name = booking_company_display_name(booking)
            # لا تكرر الاسم إن كان اسم النزيل هو نفسه اسم الشركة
            if (
                company_name
                and guest
                and company_name.strip().casefold() == guest.strip().casefold()
            ):
                company_name = None
            booking_id = booking.id
            check_in = booking.check_in
            check_out = booking.check_out
            check_in_time = (getattr(booking, "check_in_time", None) or None)
            check_out_time = (getattr(booking, "check_out_time", None) or None)
            adults_n = max(0, int(getattr(booking, "adults", 0) or 0))
            children_n = max(0, int(getattr(booking, "children", 0) or 0))
            guests_count = booking_occupants_count(booking, db=db)
        elif room.physical_status == RoomPhysicalStatus.OCCUPIED and room.guest_name:
            guest = room.guest_name.strip()
            guests_count = 1

        if not room.is_active:
            counts["inactive"] += 1
        elif key == "available":
            counts["available"] += 1
        elif key in ("occupied",):
            counts["occupied"] += 1
        elif key == "reserved":
            counts["reserved"] += 1
        elif key in ("dirty", "cleaning"):
            counts["dirty"] += 1
        elif key == "maintenance":
            counts["maintenance"] += 1
        else:
            counts["other"] += 1

        balance_due = Decimal("0")
        amount_credit = Decimal("0")
        debt_stay = Decimal("0")
        debt_laundry = Decimal("0")
        debt_restaurant = Decimal("0")
        debt_watch = False
        pay_status = ""
        pay_label = ""
        checkout_today = False
        is_overstay = False
        is_extended = False

        if booking is not None and booking.booking_status == BookingStatus.CHECKED_IN:
            from modules.hotel.late_checkout import is_booking_overstay

            pay = pay_by_booking.get(int(booking.id)) or {}
            balance_due = Decimal(str(pay.get("due") or 0)).quantize(Decimal("0.001"))
            amount_credit = Decimal(str(pay.get("credit") or 0)).quantize(Decimal("0.001"))
            wallet_credit = Decimal(str(pay.get("wallet_credit") or 0)).quantize(
                Decimal("0.001")
            )
            if balance_due > Decimal("0.001"):
                # تقسيم تقريبي للوحة الاستقبال — التفاصيل الدقيقة في صفحة الحجز
                debt_stay = balance_due
                debt_laundry = Decimal("0")
                debt_restaurant = Decimal("0")
                amount_credit = Decimal("0")
            else:
                debt_stay = Decimal("0")
                debt_laundry = Decimal("0")
                debt_restaurant = Decimal("0")
                if wallet_credit > amount_credit:
                    amount_credit = wallet_credit
            checkout_today = booking.check_out == day
            planned_out = getattr(booking, "planned_check_out", None) or getattr(
                booking, "scheduled_check_out", None
            )
            if (
                planned_out
                and booking.check_out
                and booking.check_out > planned_out
            ):
                is_extended = True
            try:
                is_overstay = is_booking_overstay(db, booking)
            except Exception:  # noqa: BLE001
                is_overstay = False
            # أولوية الحالات المرئية (تصميم PMS الاستقبال):
            # Overstay → بانتظار السداد → تمديد → مشغولة
            if is_overstay:
                label = "منتهي وقت المغادرة"
                key = "overstay"
            elif balance_due > Decimal("0.001"):
                label = "بانتظار السداد"
                key = "await_pay"
            elif is_extended:
                label = "تمديد إقامة"
                key = "extended"
            debt_watch = bool(getattr(booking, "claim_wa_until_paid", False))
            paid_amt = Decimal(str(pay.get("paid") or booking.paid_amount or 0))
            total_amt = Decimal(str(pay.get("total") or (paid_amt + balance_due))).quantize(
                Decimal("0.001")
            )
            if balance_due > Decimal("0.001"):
                if paid_amt > Decimal("0.001"):
                    pay_status, pay_label = "partial", "مدفوعة جزئياً"
                else:
                    pay_status, pay_label = "unpaid", "غير مدفوعة"
            elif amount_credit > Decimal("0.001") or paid_amt > Decimal("0.001"):
                pay_status, pay_label = "paid", "مدفوعة"
            elif total_amt > Decimal("0.001"):
                pay_status, pay_label = "paid", "مدفوعة"
            else:
                ps = getattr(booking.payment_status, "value", str(booking.payment_status or ""))
                if ps == "FULLY_PAID":
                    pay_status, pay_label = "paid", "مدفوعة"
                elif ps == "PARTIALLY_PAID":
                    pay_status, pay_label = "partial", "مدفوعة جزئياً"
                elif ps == "UNPAID":
                    pay_status, pay_label = "unpaid", "غير مدفوعة"
        elif booking is not None and booking.booking_status in (
            BookingStatus.CONFIRMED,
            BookingStatus.PENDING,
        ):
            # حجوزات مؤكدة/معلّقة على الكرت: إجمالي المستحق أو الرصيد فقط
            pay = pay_by_booking.get(int(booking.id)) or {}
            balance_due = Decimal(str(pay.get("due") or 0)).quantize(Decimal("0.001"))
            amount_credit = Decimal(str(pay.get("credit") or 0)).quantize(Decimal("0.001"))
            if balance_due > Decimal("0.001"):
                amount_credit = Decimal("0")
            else:
                wallet_credit = Decimal(str(pay.get("wallet_credit") or 0)).quantize(
                    Decimal("0.001")
                )
                if wallet_credit > amount_credit:
                    amount_credit = wallet_credit
            paid_amt = Decimal(str(pay.get("paid") or booking.paid_amount or 0))
            if balance_due > Decimal("0.001"):
                if paid_amt > Decimal("0.001"):
                    pay_status, pay_label = "partial", "مدفوعة جزئياً"
                else:
                    pay_status, pay_label = "unpaid", "غير مدفوعة"
            elif amount_credit > Decimal("0.001") or paid_amt > Decimal("0.001"):
                pay_status, pay_label = "paid", "مدفوعة"
        elif key == "occupied" and room.is_active:
            # مشغولة بلا حجز مفتوح: لا تُحسب فواتير المطعم ديناً على الشقة هنا
            # (تظهر في تسوية الحسابات حتى تُربط بحجز)
            pass

        rentable_from, list_in_available = _rentable_window(
            day=day, key=key, booking=booking, upcoming=upcoming
        )
        if list_in_available and not avail and rentable_from is not None:
            detail_bits = [f"متاحة من {rentable_from.strftime('%Y-%m-%d')}"]
            if upcoming_check_in is not None:
                detail_bits.append(
                    f"حجز قادم {upcoming_check_in.strftime('%Y-%m-%d')}"
                    + (
                        f" → {upcoming_check_out.strftime('%Y-%m-%d')}"
                        if upcoming_check_out
                        else ""
                    )
                    + (f" — {upcoming_guest_name}" if upcoming_guest_name else "")
                )
            status_detail = " — ".join(detail_bits)

        cards.append(
            RoomDashboardCard(
                room_id=room.id,
                display_name=room_display_name(room),
                number=room.number,
                floor=room.floor,
                property_name=property_name,
                nightly_price=_nightly_price_for_room(db, room, day),
                capacity_adults=int(rt.capacity_adults if rt else 2),
                capacity_children=int(rt.capacity_children if rt else 0),
                is_available=avail,
                status_label=label,
                status_key=key,
                status_detail=status_detail,
                guest_name=guest,
                booking_id=booking_id,
                check_in=check_in,
                check_out=check_out,
                check_in_time=check_in_time,
                check_out_time=check_out_time,
                image_url=room_image_public_url(getattr(room, "image_filename", None)),
                is_active=room.is_active,
                room_type_name=rt.name_ar if rt else None,
                rooms_count=max(0, int(getattr(room, "rooms_count", None) or 1)),
                double_beds_count=max(
                    0, int(getattr(room, "double_beds_count", None) or 0)
                ),
                single_beds_count=max(
                    0, int(getattr(room, "single_beds_count", None) or 0)
                ),
                beds_count=max(
                    0,
                    int(getattr(room, "beds_count", None) or 0)
                    or (
                        int(getattr(room, "double_beds_count", None) or 0)
                        + int(getattr(room, "single_beds_count", None) or 0)
                    )
                    or 1,
                ),
                allows_infant=bool(getattr(room, "allows_infant", False)),
                balance_due=balance_due,
                amount_credit=amount_credit,
                debt_stay=debt_stay,
                debt_laundry=debt_laundry,
                debt_restaurant=debt_restaurant,
                debt_watch=debt_watch,
                pay_status=pay_status,
                pay_label=pay_label,
                checkout_today=checkout_today,
                is_overstay=is_overstay,
                is_extended=is_extended,
                upcoming_booking_id=upcoming_booking_id,
                upcoming_check_in=upcoming_check_in,
                upcoming_check_out=upcoming_check_out,
                upcoming_guest_name=upcoming_guest_name,
                rentable_from=rentable_from,
                list_in_available=list_in_available,
                guest_phone=guest_phone,
                company_name=company_name,
                guests_count=guests_count,
                adults=adults_n,
                children=children_n,
            )
        )

    return cards, counts


def build_front_desk_summary(
    db: Session,
    *,
    cards: list[RoomDashboardCard],
    counts: dict[str, int],
    day: date | None = None,
    property_id: int = 1,
) -> FrontDeskSummary:
    day = day or date.today()
    zero = Decimal("0")

    active_bookings = list(
        db.scalars(
            select(HotelBooking)
            .where(
                HotelBooking.property_id == property_id,
                HotelBooking.booking_status.in_(
                    [
                        BookingStatus.PENDING,
                        BookingStatus.CONFIRMED,
                        BookingStatus.CHECKED_IN,
                    ]
                ),
                HotelBooking.check_out >= day,
            )
            .order_by(HotelBooking.check_in.asc(), HotelBooking.id.asc())
        ).all()
    )

    checkout_list = [
        b
        for b in active_bookings
        if b.check_out == day and b.booking_status == BookingStatus.CHECKED_IN
    ]
    arrivals_list = [
        b
        for b in active_bookings
        if b.check_in == day
        and b.booking_status in (BookingStatus.CONFIRMED, BookingStatus.PENDING)
    ]
    online_list = [
        b
        for b in active_bookings
        if b.booking_status == BookingStatus.PENDING
        or (
            b.source == BookingSource.PORTAL
            and b.booking_status == BookingStatus.CONFIRMED
            and b.room_id is None
        )
    ]

    debt_stay_total = sum((c.debt_stay for c in cards), zero)
    debt_laundry_total = sum((c.debt_laundry for c in cards), zero)
    debt_restaurant_total = sum((c.debt_restaurant for c in cards), zero)
    debt_grand_total = sum((c.balance_due for c in cards), zero)

    debt_stay_rooms = sum(1 for c in cards if c.debt_stay > zero)
    debt_laundry_rooms = sum(1 for c in cards if c.debt_laundry > zero)
    debt_restaurant_rooms = sum(1 for c in cards if c.debt_restaurant > zero)

    alerts: list[DebtAlertRow] = []
    for c in cards:
        label = c.display_name
        if c.debt_stay > zero:
            alerts.append(
                DebtAlertRow(
                    room_id=c.room_id,
                    room_label=label,
                    booking_id=c.booking_id,
                    guest_name=c.guest_name,
                    amount=c.debt_stay,
                    category="stay",
                    category_label="إقامة",
                )
            )
        if c.debt_laundry > zero:
            alerts.append(
                DebtAlertRow(
                    room_id=c.room_id,
                    room_label=label,
                    booking_id=c.booking_id,
                    guest_name=c.guest_name,
                    amount=c.debt_laundry,
                    category="laundry",
                    category_label="مغسلة",
                )
            )
        if c.debt_restaurant > zero:
            alerts.append(
                DebtAlertRow(
                    room_id=c.room_id,
                    room_label=label,
                    booking_id=c.booking_id,
                    guest_name=c.guest_name,
                    amount=c.debt_restaurant,
                    category="restaurant",
                    category_label="مطعم",
                )
            )
    alerts.sort(key=lambda r: (r.amount, r.room_label), reverse=True)

    breakfast_keys = {
        "occupied",
        "reserved",
        "overstay",
        "await_pay",
        "extended",
    }
    guests_total = sum(
        int(c.guests_count or 0)
        for c in cards
        if c.status_key in breakfast_keys and int(c.guests_count or 0) > 0
    )
    guests_rooms = sum(
        1
        for c in cards
        if c.status_key in breakfast_keys and int(c.guests_count or 0) > 0
    )

    return FrontDeskSummary(
        available=int(counts.get("available", 0)),
        occupied=int(counts.get("occupied", 0)),
        reserved=int(counts.get("reserved", 0)),
        dirty=int(counts.get("dirty", 0)),
        maintenance=int(counts.get("maintenance", 0)),
        checkout_due=len(checkout_list),
        arrivals_today=len(arrivals_list),
        online_requests=len(online_list),
        debt_stay_total=debt_stay_total.quantize(Decimal("0.001")),
        debt_laundry_total=debt_laundry_total.quantize(Decimal("0.001")),
        debt_restaurant_total=debt_restaurant_total.quantize(Decimal("0.001")),
        debt_grand_total=debt_grand_total.quantize(Decimal("0.001")),
        debt_stay_rooms=debt_stay_rooms,
        debt_laundry_rooms=debt_laundry_rooms,
        debt_restaurant_rooms=debt_restaurant_rooms,
        checkout_list=checkout_list,
        arrivals_list=arrivals_list,
        online_list=online_list,
        debt_alerts=alerts,
        guests_total=int(guests_total),
        guests_rooms=int(guests_rooms),
    )


# مفاتيح بطاقات الملخص → عنوان عربي للتركيز
DASHBOARD_VIEW_LABELS: dict[str, str] = {
    "available": "الشقق المتاحة",
    "occupied": "الشقق المشغولة",
    "checkout": "مغادرة اليوم",
    "arrivals": "وصول اليوم",
    "online": "طلبات الحجز الأونلاين",
    "reserved": "الشقق المحجوزة",
    "dirty": "شقق للتنظيف",
    "maintenance": "شقق الصيانة",
    "debt_stay": "مستحقات الإقامة",
    "debt_laundry": "مستحقات المغسلة",
    "debt_restaurant": "مستحقات المطعم",
}


def normalize_dashboard_view(raw: str | None) -> str | None:
    key = (raw or "").strip().lower()
    if key in DASHBOARD_VIEW_LABELS:
        return key
    return None


def filter_dashboard_by_view(
    cards: list[RoomDashboardCard],
    summary: FrontDeskSummary,
    view: str | None,
) -> tuple[list[RoomDashboardCard], FrontDeskSummary, str | None]:
    """يُضيّق خريطة الشقق والقوائم حسب بطاقة الملخص المختارة."""
    view = normalize_dashboard_view(view)
    if view is None:
        return cards, summary, None

    zero = Decimal("0")
    filtered = list(cards)
    checkout_list = list(summary.checkout_list)
    arrivals_list = list(summary.arrivals_list)
    online_list = list(summary.online_list)
    debt_alerts = list(summary.debt_alerts)

    if view == "available":
        # الشقق المتاحة الآن فقط — بلا مشغولة/محجوزة حتى لو وُجدت نافذة تأجير لاحقاً
        filtered = [
            c for c in cards if c.is_active and c.status_key == "available"
        ]
        checkout_list, arrivals_list, online_list, debt_alerts = [], [], [], []
    elif view == "occupied":
        filtered = [
            c
            for c in cards
            if c.is_active
            and c.status_key
            in ("occupied", "overstay", "await_pay", "extended")
        ]
        checkout_list, arrivals_list, online_list = [], [], []
        debt_alerts = [a for a in debt_alerts if a.room_id in {c.room_id for c in filtered}]
    elif view == "checkout":
        room_ids = {int(b.room_id) for b in checkout_list if getattr(b, "room_id", None)}
        filtered = [
            c for c in cards if c.checkout_today or (c.room_id in room_ids)
        ]
        arrivals_list, online_list = [], []
        debt_alerts = [a for a in debt_alerts if a.room_id in {c.room_id for c in filtered}]
    elif view == "arrivals":
        room_ids = {int(b.room_id) for b in arrivals_list if getattr(b, "room_id", None)}
        filtered = [c for c in cards if c.room_id in room_ids] if room_ids else []
        checkout_list, online_list, debt_alerts = [], [], []
    elif view == "online":
        room_ids = {int(b.room_id) for b in online_list if getattr(b, "room_id", None)}
        filtered = [c for c in cards if c.room_id in room_ids] if room_ids else []
        checkout_list, arrivals_list, debt_alerts = [], [], []
    elif view == "reserved":
        filtered = [c for c in cards if c.is_active and c.status_key == "reserved"]
        checkout_list, arrivals_list, online_list, debt_alerts = [], [], [], []
    elif view == "dirty":
        filtered = [
            c for c in cards if c.is_active and c.status_key in ("dirty", "cleaning")
        ]
        checkout_list, arrivals_list, online_list, debt_alerts = [], [], [], []
    elif view == "maintenance":
        filtered = [c for c in cards if c.status_key == "maintenance"]
        checkout_list, arrivals_list, online_list, debt_alerts = [], [], [], []
    elif view == "debt_stay":
        filtered = [c for c in cards if c.debt_stay > zero]
        checkout_list, arrivals_list, online_list = [], [], []
        debt_alerts = [a for a in debt_alerts if a.category == "stay"]
    elif view == "debt_laundry":
        filtered = [c for c in cards if c.debt_laundry > zero]
        checkout_list, arrivals_list, online_list = [], [], []
        debt_alerts = [a for a in debt_alerts if a.category == "laundry"]
    elif view == "debt_restaurant":
        filtered = [c for c in cards if c.debt_restaurant > zero]
        checkout_list, arrivals_list, online_list = [], [], []
        debt_alerts = [a for a in debt_alerts if a.category == "restaurant"]

    focused = FrontDeskSummary(
        available=summary.available,
        occupied=summary.occupied,
        reserved=summary.reserved,
        dirty=summary.dirty,
        maintenance=summary.maintenance,
        checkout_due=summary.checkout_due,
        arrivals_today=summary.arrivals_today,
        online_requests=summary.online_requests,
        debt_stay_total=summary.debt_stay_total,
        debt_laundry_total=summary.debt_laundry_total,
        debt_restaurant_total=summary.debt_restaurant_total,
        debt_grand_total=summary.debt_grand_total,
        debt_stay_rooms=summary.debt_stay_rooms,
        debt_laundry_rooms=summary.debt_laundry_rooms,
        debt_restaurant_rooms=summary.debt_restaurant_rooms,
        checkout_list=checkout_list,
        arrivals_list=arrivals_list,
        online_list=online_list,
        debt_alerts=debt_alerts,
        guests_total=summary.guests_total,
        guests_rooms=summary.guests_rooms,
    )
    return filtered, focused, DASHBOARD_VIEW_LABELS.get(view)

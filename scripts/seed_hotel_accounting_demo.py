"""تجربة محاسبية: 3 حجوزات + وجبات/غسيل + مغادرة مبكرة + تسليم جلسة للخزينة.

السيناريو:
  1) نزيل 0917122552 — 3 ليالي + وجبات + غسيل
  2) نزيل 0923594689 — 8 ليالي، دفع كامل، تقديم المغادرة إلى 5 ليالي + استرداد 3 ليالي
  3) نزيل 0911542361 — 5 ليالي، دفع جزئي
  ثم إقفال جلسة الاستقبال وتسليم العهدة لأمين الخزينة.

التشغيل:
    python scripts/seed_hotel_accounting_demo.py
    python scripts/seed_hotel_accounting_demo.py --no-clear   # بدون تصفير الحركات
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

def _import_all_models() -> None:
    """تحميل كل نماذج SQLAlchemy كما في app/main.py."""
    import modules.authz.models  # noqa: F401
    import modules.catalog.models  # noqa: F401
    import modules.customers.models  # noqa: F401
    import modules.dashboard_notify.models  # noqa: F401
    import modules.delivery.models  # noqa: F401
    import modules.gl.models  # noqa: F401
    import modules.hotel.booking_models  # noqa: F401
    import modules.hotel.company_agreement_models  # noqa: F401
    import modules.hotel.models  # noqa: F401
    import modules.hotel.shift_models  # noqa: F401
    import modules.hr.models  # noqa: F401
    import modules.inventory.models  # noqa: F401
    import modules.kds.models  # noqa: F401
    import modules.marketing_room.models  # noqa: F401
    import modules.messaging.models  # noqa: F401
    import modules.notifications.models  # noqa: F401
    import modules.payments.models  # noqa: F401
    import modules.payments.purchase_advance_models  # noqa: F401
    import modules.payments.shift_handover_models  # noqa: F401
    import modules.payments.shift_variance_models  # noqa: F401
    import modules.payments.treasury_session_models  # noqa: F401
    import modules.pos_shifts.models  # noqa: F401
    import modules.printing.models  # noqa: F401
    import modules.refunds.models  # noqa: F401
    import modules.sales.models  # noqa: F401
    import modules.security.supervisor_otp  # noqa: F401
    import modules.settings.models  # noqa: F401
    import modules.seo.models  # noqa: F401
    import modules.shop.models  # noqa: F401
    import modules.sync.models  # noqa: F401
    import modules.web_marketing.models  # noqa: F401


_import_all_models()

from sqlalchemy import select

from infra.db import get_session_factory
from modules.authz.models import Role, User
from modules.authz.service import hash_password, seed_if_empty
from modules.backup.service import clear_transactions
from modules.hotel.availability import RoomPhysicalStatus
from modules.hotel.booking_models import HotelRoomType
from modules.hotel.booking_service import (
    BookingError,
    add_booking_service,
    change_departure_date,
    check_in_booking,
    confirm_booking,
    create_booking,
    ensure_default_property,
    ensure_default_room_types,
    list_room_types,
    record_payment,
    refund_booking_credit,
)
from modules.hotel.folio import build_folio, build_guest_account, folio_debt_breakdown
from modules.hotel.models import HotelRoom
from modules.hotel.shift_close_rows import hotel_shift_expected_drawers
from modules.hotel.shift_service import close_shift, get_open_shift, open_shift
from modules.hotel.shift_activity import compute_hotel_shift_activity
from modules.hotel.shift_service import ensure_utc
from modules.hr.models import Employee, EmployeeStatus
from modules.payments.service import ensure_hotel_reception_payment_methods
from modules.payments.shift_handovers import confirm_cash_carry, list_incoming_cash_handovers
from modules.platform.business_domain import BusinessDomain
from modules.settings.service import set_setting

NIGHTLY = Decimal("100.000")
DEMO_PWD = "demo1234"
ROOM_NUMBERS = ("DEMO-101", "DEMO-102", "DEMO-103")

GUESTS = (
    {"phone": "0917122552", "name": "نزيل تجربة — 3 ليالي", "nights": 3, "room_idx": 0},
    {"phone": "0923594689", "name": "نزيل تجربة — 8 ليالي", "nights": 8, "room_idx": 1},
    {"phone": "0911542361", "name": "نزيل تجربة — 5 ليالي", "nights": 5, "room_idx": 2},
)


def _money(x) -> str:
    return f"{Decimal(str(x or 0)).quantize(Decimal('0.001')):.3f}"


def _ensure_admin(db):
    admin = db.scalar(select(User).where(User.username == "admin"))
    if admin is None:
        seed_if_empty(db)
        admin = db.scalar(select(User).where(User.username == "admin"))
    if admin is None:
        admin = db.scalars(select(User).limit(1)).first()
    if admin is None:
        raise RuntimeError("لا يوجد مستخدم admin — شغّل التطبيق مرة واحدة أولاً.")
    return admin


def _ensure_demo_rooms(db, room_type_id: int) -> list[HotelRoom]:
    rooms: list[HotelRoom] = []
    for num in ROOM_NUMBERS:
        row = db.scalar(select(HotelRoom).where(HotelRoom.number == num))
        if row is None:
            row = HotelRoom(
                number=num,
                name_ar=f"شقة {num}",
                room_type_id=room_type_id,
                nightly_price=NIGHTLY,
                physical_status=RoomPhysicalStatus.AVAILABLE,
                is_active=True,
            )
            db.add(row)
            db.flush()
        else:
            row.room_type_id = room_type_id
            row.nightly_price = NIGHTLY
            row.physical_status = RoomPhysicalStatus.AVAILABLE
            row.is_active = True
        rooms.append(row)
    return rooms


def _ensure_hotel_employee(
    db,
    *,
    username: str,
    full_name: str,
    role_name_ar: str = "موظف استقبال",
) -> Employee:
    user = db.scalar(select(User).where(User.username == username))
    role = db.scalar(select(Role).where(Role.name_ar == role_name_ar))
    if role is None:
        role = db.scalars(select(Role).limit(1)).first()
    if user is None:
        user = User(
            username=username,
            password_hash=hash_password(DEMO_PWD),
            is_active=True,
            view_scope=BusinessDomain.HOTEL.value,
            roles=[role] if role else [],
        )
        db.add(user)
        db.flush()
    emp = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if emp is None:
        emp = Employee(
            full_name_ar=full_name,
            job_title="استقبال فندق",
            phone=username,
            status=EmployeeStatus.ACTIVE,
            user_id=user.id,
            is_hotel_front=True,
            business_domain=BusinessDomain.HOTEL.value,
        )
        db.add(emp)
        db.flush()
    else:
        emp.is_hotel_front = True
        emp.status = EmployeeStatus.ACTIVE
        emp.business_domain = BusinessDomain.HOTEL.value
    return emp


def _print_booking_summary(db, booking_id: int, label: str) -> None:
    if hasattr(db, "_folio_build_cache"):
        delattr(db, "_folio_build_cache")
    folio = build_folio(db, booking_id)
    guest = build_guest_account(db, booking_id)
    brk = folio_debt_breakdown(db, booking_id)
    extras = []
    if brk.laundry > 0:
        extras.append(f"غسيل {_money(brk.laundry)}")
    if brk.restaurant > 0:
        extras.append(f"مطعm {_money(brk.restaurant)}")
    if brk.other_services > 0:
        extras.append(f"خدمات {_money(brk.other_services)}")
    extra_txt = (" | " + " · ".join(extras)) if extras else ""
    print(f"\n  [{label}]")
    print(
        f"    إقامة: {_money(folio.accommodation)} | إجمالي: {_money(folio.total)}"
        f" | مدفوع: {_money(folio.paid)} | متبقٍ: {_money(guest.amount_due)}"
        f" | رصيد للنزيل: {_money(guest.amount_credit)}{extra_txt}"
    )


def main(*, do_clear: bool = True) -> None:
    db = get_session_factory()()
    try:
        admin = _ensure_admin(db)
        if do_clear:
            print("⏳ تصفير حركات قاعدة البيانات...")
            counts = clear_transactions(db, keep_fixed_assets=True)
            db.commit()
            print(f"   تم حذف {sum(counts.values())} سجل.")

        set_setting(db, "hotel_booking_prepayment_percent", "100")
        prop = ensure_default_property(db)
        ensure_default_room_types(db, property_id=int(prop.id))
        pms = ensure_hotel_reception_payment_methods(db)
        cash_pm = pms["CASH"]

        rtypes = list_room_types(db, only_active=True)
        if not rtypes:
            raise RuntimeError("لا يوجد نوع غرفة — تحقق من إعدادات الفندق.")
        room_type_id = int(rtypes[0].id)
        rooms = _ensure_demo_rooms(db, room_type_id)

        emp_reception = _ensure_hotel_employee(
            db, username="reception_demo", full_name="موظف استقبال — تجربة"
        )
        emp_cashier = _ensure_hotel_employee(
            db, username="cashier_demo", full_name="أمين خزينة — تجربة"
        )
        db.commit()

        if get_open_shift(db) is not None:
            raise RuntimeError("يوجد جلسة فندق مفتوحة — أغلقها من الواجهة ثم أعد التشغيل.")

        today = date.today()
        check_in = today - timedelta(days=2)

        shift = open_shift(
            db,
            user_id=int(admin.id),
            employee_id=int(emp_reception.id),
            opening_cash=Decimal("0"),
            opening_note="جلسة تجربة محاسبية — استقبال",
        )
        db.commit()
        print(f"\n✅ فُتحت جلسة الاستقبال #{shift.id} — موظف: {emp_reception.full_name_ar}")

        bookings = []
        for spec in GUESTS:
            co = check_in + timedelta(days=int(spec["nights"]))
            room = rooms[int(spec["room_idx"])]
            acc = (NIGHTLY * Decimal(spec["nights"])).quantize(Decimal("0.001"))
            b = create_booking(
                db,
                guest_name=spec["name"],
                guest_phone=spec["phone"],
                guest_email=None,
                check_in=check_in,
                check_out=co,
                room_type_id=room_type_id,
                room_id=int(room.id),
                nightly_rate=NIGHTLY,
                auto_confirm=False,
                notify_created=False,
                user_id=int(admin.id),
            )
            record_payment(
                db,
                int(b.id),
                amount=acc,
                payment_method_id=int(cash_pm.id),
                is_deposit=True,
                note=f"دفع إقامة {spec['nights']} ليالي — تجربة",
                user_id=int(admin.id),
                notify=True,
                hotel_shift_id=int(shift.id),
                employee_id=int(emp_reception.id),
            )
            confirm_booking(db, int(b.id), user_id=int(admin.id), notify=False)
            check_in_booking(
                db,
                int(b.id),
                room_id=int(room.id),
                user_id=int(admin.id),
            )
            bookings.append((spec, b))
            db.flush()

        # نزيل 1: وجبات + غسيل
        b1 = bookings[0][1]
        add_booking_service(
            db,
            int(b1.id),
            name_ar="وجبة غداء — تجربة",
            quantity=Decimal("2"),
            unit_price=Decimal("35.000"),
            user_id=int(admin.id),
            notify=False,
        )
        add_booking_service(
            db,
            int(b1.id),
            name_ar="غسيل — قميص",
            quantity=Decimal("3"),
            unit_price=Decimal("15.000"),
            user_id=int(admin.id),
            notify=False,
        )

        # نزيل 2: تقديم المغadرة 8→5 ليالي + استرداد 3 ليالي (بدون تسجيل مغادرة)
        b2 = bookings[1][1]
        new_out = check_in + timedelta(days=5)
        change_departure_date(
            db,
            int(b2.id),
            new_out,
            user_id=int(admin.id),
            reason="مغادرة مبكرة — تجربة محاسبية (5 ليالي فقط)",
        )
        refund_amt = (NIGHTLY * Decimal("3")).quantize(Decimal("0.001"))
        refund_booking_credit(
            db,
            b2,
            amount=refund_amt,
            payment_method_id=int(cash_pm.id),
            user_id=int(admin.id),
            reason="استرداد 3 ليالي — مغادرة مبكرة (تجربة)",
            hotel_shift_id=int(shift.id),
            employee_id=int(emp_reception.id),
        )
        db.refresh(b2)

        # نزيل 3: دفع جزئي إضافي (200 من 500 — الإقامة دُفعت مسبقاً، هذا قبض إضافي للعرض)
        # الإقامة 500 دُفعت كاملة عند الحجز؛ نترك خدمة بسيطة غير مدفوعة
        b3 = bookings[2][1]
        add_booking_service(
            db,
            int(b3.id),
            name_ar="خدمة إضافية — تجربة",
            quantity=Decimal("1"),
            unit_price=Decimal("50.000"),
            user_id=int(admin.id),
            notify=False,
        )

        db.commit()

        # إقفال الجلسة وتسليم العهدة
        db.refresh(shift)
        end_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        activity = compute_hotel_shift_activity(db, ensure_utc(shift.opened_at), end_at)
        exp_cash, exp_bank, _, _ = hotel_shift_expected_drawers(db, shift, activity)
        print(f"\n💰 متوقع في درج الجلسة: كاش {_money(exp_cash)} | مصرف {_money(exp_bank)}")

        close_shift(
            db,
            int(shift.id),
            user_id=int(admin.id),
            counted_cash=exp_cash,
            counted_bank=exp_bank,
            require_counts=True,
            close_destination="next_shift",
            enforce_close_policy=False,
            carried_to_employee_id=int(emp_cashier.id),
            closing_note="إقفال تجربة — تسليم لأمين الخزينة",
        )
        db.commit()

        incoming = list_incoming_cash_handovers(db, int(emp_cashier.id))
        if not incoming:
            raise RuntimeError("لم يُنشأ تسليم عهدة للخزينة.")
        ho = incoming[0]
        confirm_cash_carry(
            db,
            handover_id=int(ho.id),
            received_cash=ho.claimed_cash,
            received_bank=ho.claimed_bank,
            user_id=int(admin.id),
            confirmer_employee_id=int(emp_cashier.id),
        )
        db.commit()
        print(f"✅ استلم أمين الخزينة العهدة — مرجع {ho.ref}")

        shift2 = open_shift(
            db,
            user_id=int(admin.id),
            employee_id=int(emp_cashier.id),
            received_cash=ho.claimed_cash,
            received_bank=ho.claimed_bank,
            opening_note="جلسة أمين الخزينة — بعد استلام العهدة",
        )
        db.commit()
        print(f"✅ فُتحت جلسة أمين الخزينة #{shift2.id}")

        print("\n" + "=" * 60)
        print("ملخص الحجوزات (بعد العمليات)")
        print("=" * 60)
        for spec, b in bookings:
            db.refresh(b)
            _print_booking_summary(db, int(b.id), f"{spec['phone']} — {spec['nights']} ليالي")

        print("\n" + "=" * 60)
        print("تفاصيل متوقعة للتحقق اليدوي")
        print("=" * 60)
        print(f"  سعر الليلة: {_money(NIGHTLY)} د.ل")
        print("  0917122552: إقامة 300 + وجبات 70 + غسيل 45 = 415 — مدفوع 300 → متبقٍ 115")
        print("  0923594689: إقامة 500 (8→5) — دفع 800 − استرداد 300 = 500 → خالص")
        print("  0911542361: إقامة 500 + خدمة 50 = 550 — مدفوع 500 → متبقٍ 50")
        print(f"\n  جلسة الاستقبال: #{shift.id} (مغلقة)")
        print(f"  جلسة الخزينة: #{shift2.id} (مفتوحة)")
        print(f"  حسابات الدخول: reception_demo / cashier_demo — كلمة المرور: {DEMO_PWD}")
        print("\n✅ انتهت التجربة بنجاح.")

    except BookingError as exc:
        db.rollback()
        print(f"\n❌ خطأ حجز: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="تجربة محاسبية — 3 حجوزات فندق")
    parser.add_argument(
        "--no-clear",
        action="store_true",
        help="لا تصفّر الحركات قبل التجربة",
    )
    args = parser.parse_args()
    main(do_clear=not args.no_clear)

from __future__ import annotations

import enum
import json
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, case, event, select
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import object_session

from infra.config import get_settings
from infra.db import Base
from modules.sales.service import SalesError, create_online_sale_completed
from modules.sync.models import (
    SyncEvent,
    SyncEventAction,
    SyncEventStatus,
    SyncIncomingEvent,
    SyncRecordMap,
    SyncState,
)

log = logging.getLogger("sync")

# جداول تُسجَّل محلياً أثناء الأوفلاين ثم تُدفع عند عودة الاتصال
# (يجب أن تطابق قائمة السيرفر المركزي بعد نشر التحديث هناك)
TRACKED_TABLES = {
    "sales",
    "products",
    "product_categories",
    "customers",
    "sale_payments",
    "hotel_rooms",
    "hotel_room_types",
    "hotel_bookings",
    "hotel_booking_guests",
    "hotel_booking_room_assignments",
    "hotel_booking_services",
    "hotel_booking_payments",
    "hotel_booking_debts",
    "hotel_invoices",
    "hotel_invoice_items",
    "hotel_laundry_items",
    "hotel_service_catalog",
    "hotel_rate_plans",
    "hotel_pricing_rules",
    "hotel_pricing_events",
    "hotel_pricing_event_rates",
    "hotel_room_charges",
    "hotel_booking_payment_refunds",
    "hotel_properties",
    "hotel_company_agreements",
    "hotel_company_agreement_services",
    "hotel_booking_service_rules",
    "hotel_shifts",
    "hotel_daily_closings",
    "purchases",
    "purchase_lines",
    "purchase_payments",
    "purchase_orders",
    "purchase_order_lines",
    "purchase_advances",
    "recurring_costs",
    "payment_methods",
    "payment_transfers",
    "refund_payments",
    "sale_returns",
    "sale_return_lines",
    "hr_departments",
    "hr_employees",
    "hr_work_shifts",
    "hr_attendance",
    "hr_advances",
    "hr_advance_repayments",
    "hr_payroll_runs",
    "hr_payroll_entries",
    "hr_employee_deductions",
    "hr_deduction_repayments",
    "hr_employee_bonuses",
    "hr_employee_meal_wallets",
    "hr_employee_meal_redemptions",
    "customer_wallet_transactions",
    "loyalty_transactions",
    "wallet_refund_requests",
    "warehouses",
    "warehouse_transfers",
    "warehouse_transfer_lines",
    "dining_tables",
    "product_units",
    "pos_shifts",
    "pos_shift_shortages",
    "shift_handovers",
    "shift_variances",
}

# تُدفع وتُسحب في الاتجاهين. عند التعارض يفوز الصف ذو الوقت الأحدث.
# الذمم والمدفوعات تخرج أولاً حتى يتطابق رقم الذمم دون انتظار باقي الصف.
_DEBT_TABLES = (
    "hotel_booking_debts",
    "hotel_booking_payments",
)
# المشتريات والمصروفات قبل لقطة الحجوزات حتى لا تنتظر مئات الصفوف.
_PURCHASE_TABLES = (
    "purchases",
    "purchase_lines",
    "purchase_payments",
    "payment_transfers",
    "hotel_booking_payment_refunds",
    "refund_payments",
    "customers",
    "customer_wallet_transactions",
    "wallet_refund_requests",
    "hr_attendance",
    "hr_employees",
    "hotel_shifts",
    "pos_shifts",
)
_PRIORITY_TABLES = _DEBT_TABLES + _PURCHASE_TABLES + (
    "hotel_room_charges",
    "hotel_bookings",
    "hotel_rooms",
    "hotel_booking_room_assignments",
)

# ربط المفاتيح الأجنبية الشائعة عند تطبيق أحداث بعيدة
_FK_TABLE_HINTS: dict[tuple[str, str], str] = {
    ("products", "category_id"): "product_categories",
    ("sales", "customer_id"): "customers",
    ("sales", "booking_id"): "hotel_bookings",
    ("sales", "room_id"): "hotel_rooms",
    ("sale_payments", "sale_id"): "sales",
    ("hotel_rooms", "room_type_id"): "hotel_room_types",
    ("hotel_bookings", "room_type_id"): "hotel_room_types",
    ("hotel_booking_guests", "booking_id"): "hotel_bookings",
    ("hotel_booking_room_assignments", "booking_id"): "hotel_bookings",
    ("hotel_booking_room_assignments", "room_id"): "hotel_rooms",
    ("hotel_booking_services", "booking_id"): "hotel_bookings",
    ("hotel_booking_payments", "booking_id"): "hotel_bookings",
    ("hotel_booking_debts", "booking_id"): "hotel_bookings",
    ("hotel_invoices", "booking_id"): "hotel_bookings",
    ("hotel_invoice_items", "invoice_id"): "hotel_invoices",
    ("hotel_laundry_items", "product_id"): "products",
    ("hotel_pricing_event_rates", "event_id"): "hotel_pricing_events",
    ("hotel_pricing_rules", "room_type_id"): "hotel_room_types",
    ("hotel_room_charges", "room_id"): "hotel_rooms",
    ("hotel_room_charges", "booking_id"): "hotel_bookings",
    ("purchases", "payment_method_id"): "payment_methods",
    ("purchases", "warehouse_id"): "warehouses",
    ("purchase_lines", "purchase_id"): "purchases",
    ("purchase_lines", "product_id"): "products",
    ("purchase_payments", "purchase_id"): "purchases",
    ("purchase_payments", "payment_method_id"): "payment_methods",
    ("purchase_order_lines", "order_id"): "purchase_orders",
    ("purchase_order_lines", "product_id"): "products",
    ("payment_transfers", "from_payment_method_id"): "payment_methods",
    ("payment_transfers", "to_payment_method_id"): "payment_methods",
    ("hotel_booking_payment_refunds", "payment_id"): "hotel_booking_payments",
    ("sale_return_lines", "sale_return_id"): "sale_returns",
    ("hr_attendance", "employee_id"): "hr_employees",
    ("hr_employees", "department_id"): "hr_departments",
    ("hr_advances", "employee_id"): "hr_employees",
    ("hr_payroll_entries", "employee_id"): "hr_employees",
    ("hr_payroll_entries", "run_id"): "hr_payroll_runs",
    ("customer_wallet_transactions", "customer_id"): "customers",
    ("warehouse_transfer_lines", "transfer_id"): "warehouse_transfers",
}

MAX_SYNC_RETRIES = 50

# حذف قادم من الطرف الآخر لا يمسح تشغيلاً محلياً. التعديل الأحدث يصل، والحذف البعيد يُتجاهل.
_LOCAL_PROTECTED_TABLES = frozenset(
    {
        "hotel_bookings",
        "hotel_rooms",
        "hotel_booking_room_assignments",
        "hotel_booking_payments",
        "hotel_booking_debts",
        "hotel_booking_payment_refunds",
        "customers",
        "customer_wallet_transactions",
        "wallet_refund_requests",
        "refund_payments",
        "payment_transfers",
    }
)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _generate_event_id() -> str:
    return f"{now_utc().strftime('%Y%m%d%H%M%S%f')}-{uuid.uuid4().hex[:8]}"


def get_site_id() -> str:
    site = get_settings().sync_site_id
    return (site or "local").strip() or "local"


def _serialize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _serialize_record(instance: Any) -> str:
    data = {}
    for col in instance.__table__.columns:
        data[col.name] = _serialize_value(getattr(instance, col.name, None))
    # الفاتورة تحتاج البنود لتطبيقها على السيرفر المركزي
    if getattr(instance, "__tablename__", None) == "sales":
        lines = []
        for line in getattr(instance, "lines", None) or []:
            lines.append(
                {
                    "id": getattr(line, "id", None),
                    "product_id": getattr(line, "product_id", None),
                    "quantity": _serialize_value(getattr(line, "quantity", None)),
                    "unit_price": _serialize_value(getattr(line, "unit_price", None)),
                    "line_total": _serialize_value(getattr(line, "line_total", None)),
                    "line_note": getattr(line, "line_note", None),
                }
            )
        data["lines"] = lines
    # رقم الشقة ومرجع الحجز ثابتان بين السيرفرين حتى لو اختلف رقم الصف.
    if getattr(instance, "__tablename__", None) == "hotel_room_charges":
        room = getattr(instance, "room", None)
        number = getattr(room, "number", None) if room is not None else None
        booking_id = getattr(instance, "booking_id", None)
        reference = None
        sess = object_session(instance)
        if sess is not None:
            if not number and getattr(instance, "room_id", None):
                from modules.hotel.models import HotelRoom

                room_row = sess.get(HotelRoom, instance.room_id)
                number = getattr(room_row, "number", None)
            if booking_id:
                from modules.hotel.booking_models import HotelBooking

                booking_row = sess.get(HotelBooking, booking_id)
                reference = getattr(booking_row, "reference", None)
        if number:
            data["room_number"] = str(number)
        if reference:
            data["booking_reference"] = str(reference)
    if getattr(instance, "__tablename__", None) in ("purchases", "purchase_payments"):
        sess = object_session(instance)
        method_id = getattr(instance, "payment_method_id", None)
        if sess is not None and method_id:
            from modules.payments.models import PaymentMethod

            method = sess.get(PaymentMethod, method_id)
            name = getattr(method, "name_ar", None) if method is not None else None
            if name:
                data["payment_method_name"] = str(name)
    if getattr(instance, "__tablename__", None) == "payment_transfers":
        sess = object_session(instance)
        if sess is not None:
            from modules.payments.models import PaymentMethod

            src = sess.get(PaymentMethod, getattr(instance, "from_payment_method_id", None))
            dst = sess.get(PaymentMethod, getattr(instance, "to_payment_method_id", None))
            if src is not None and getattr(src, "name_ar", None):
                data["from_method_name"] = str(src.name_ar)
            if dst is not None and getattr(dst, "name_ar", None):
                data["to_method_name"] = str(dst.name_ar)
    if getattr(instance, "__tablename__", None) == "hr_attendance":
        sess = object_session(instance)
        if sess is not None and getattr(instance, "employee_id", None):
            from modules.hr.models import Employee

            employee = sess.get(Employee, instance.employee_id)
            name = getattr(employee, "full_name_ar", None) if employee is not None else None
            if name:
                data["employee_name"] = str(name)
    # جلسات الكاشير/الاستقبال: اسم المستخدم حتى لا يسقط التطبيق عند اختلاف أرقام users
    if getattr(instance, "__tablename__", None) in ("pos_shifts", "hotel_shifts"):
        sess = object_session(instance)
        if sess is not None:
            from modules.authz.models import User

            for col_name, out_key in (
                ("user_id", "user_username"),
                ("closed_by_id", "closed_by_username"),
                ("treasury_handoff_by_id", "treasury_handoff_username"),
            ):
                uid = getattr(instance, col_name, None)
                if not uid:
                    continue
                user = sess.get(User, int(uid))
                uname = getattr(user, "username", None) if user is not None else None
                if uname:
                    data[out_key] = str(uname)
    return json.dumps(data, ensure_ascii=False)


def _record_pk(instance: Any) -> str:
    values = [getattr(instance, c.name) for c in instance.__table__.primary_key.columns]
    return ":".join(str(v) for v in values)


def _source_timestamp(instance: Any) -> datetime:
    for attr in ("updated_at", "modified_at", "created_at"):
        val = getattr(instance, attr, None)
        if isinstance(val, datetime):
            return val
    return now_utc()


def _is_tracked(instance: Any) -> bool:
    return hasattr(instance, "__tablename__") and instance.__tablename__ in TRACKED_TABLES


def queue_hotel_front_desk(db: ORMSession) -> int:
    """إعادة إرسال كل الشقق والحجوزات. لا تُستدعى من المجدول.

    ختم الوقت على صف لم يتغير يجعل المحلي يفوز على تعديل أحدث تم في الأونلاين.
    المزامنة التلقائية ترسل الصف الذي تغيّر فقط.
    """
    from modules.hotel.booking_models import HotelBooking, HotelBookingDebt, HotelBookingPayment
    from modules.hotel.models import HotelRoom

    db.info["_sync_processing"] = True
    queued = 0
    try:
        rooms = list(db.scalars(select(HotelRoom)).all())
        bookings = list(db.scalars(select(HotelBooking)).all())
        debts = list(db.scalars(select(HotelBookingDebt)).all())
        payments = list(db.scalars(select(HotelBookingPayment)).all())
        for row in debts + payments + rooms + bookings:
            if queue_event(db, row, SyncEventAction.UPDATE.value) is not None:
                queued += 1
        db.commit()
    finally:
        db.info["_sync_processing"] = False
    return queued


# ترتيب دفع لقطة كاملة: الآباء قبل الأبناء حتى لا تُرفض المفاتيح الأجنبية على اللايف.
_FULL_SNAPSHOT_ORDER: tuple[str, ...] = (
    "product_categories",
    "products",
    "product_units",
    "payment_methods",
    "warehouses",
    "customers",
    "dining_tables",
    "hotel_properties",
    "hotel_room_types",
    "hotel_rooms",
    "hotel_rate_plans",
    "hotel_pricing_rules",
    "hotel_pricing_events",
    "hotel_pricing_event_rates",
    "hotel_service_catalog",
    "hotel_laundry_items",
    "hotel_company_agreements",
    "hotel_company_agreement_services",
    "hr_departments",
    "hr_employees",
    "hr_work_shifts",
    "hotel_bookings",
    "hotel_booking_guests",
    "hotel_booking_room_assignments",
    "hotel_booking_service_rules",
    "hotel_booking_services",
    "hotel_booking_payments",
    "hotel_booking_debts",
    "hotel_booking_payment_refunds",
    "hotel_invoices",
    "hotel_invoice_items",
    "hotel_room_charges",
    "hotel_shifts",
    "hotel_daily_closings",
    "pos_shifts",
    "pos_shift_shortages",
    "shift_handovers",
    "shift_variances",
    "sales",
    "sale_payments",
    "sale_returns",
    "sale_return_lines",
    "refund_payments",
    "purchases",
    "purchase_lines",
    "purchase_payments",
    "purchase_orders",
    "purchase_order_lines",
    "purchase_advances",
    "recurring_costs",
    "payment_transfers",
    "customer_wallet_transactions",
    "loyalty_transactions",
    "wallet_refund_requests",
    "warehouse_transfers",
    "warehouse_transfer_lines",
    "hr_attendance",
    "hr_advances",
    "hr_advance_repayments",
    "hr_payroll_runs",
    "hr_payroll_entries",
    "hr_employee_deductions",
    "hr_deduction_repayments",
    "hr_employee_bonuses",
    "hr_employee_meal_wallets",
    "hr_employee_meal_redemptions",
)


def queue_full_snapshot(db: ORMSession, *, table_names: set[str] | None = None) -> int:
    """يضع كل صفوف الجداول المتتبَّعة في طابور الدفع (محلي → مركزي). لا يُستدعى من المجدول."""
    wanted = set(TRACKED_TABLES) if table_names is None else (set(table_names) & TRACKED_TABLES)
    ordered = [t for t in _FULL_SNAPSHOT_ORDER if t in wanted]
    ordered.extend(sorted(wanted - set(ordered)))
    db.info["_sync_processing"] = True
    queued = 0
    try:
        for table in ordered:
            model = _model_for_table(table)
            if model is None:
                continue
            rows = list(db.scalars(select(model)).all())
            for row in rows:
                if table == "sales":
                    _queue_sale_snapshot(db, row, SyncEventAction.UPDATE.value)
                    queued += 1
                elif queue_event(db, row, SyncEventAction.UPDATE.value) is not None:
                    queued += 1
            db.flush()
        db.commit()
    finally:
        db.info["_sync_processing"] = False
    return queued


def reset_parked_sync_events(db: ORMSession, *, table_names: set[str] | None = None) -> int:
    """يعيد الأحداث الفاشلة المتوقفة إلى pending لإعادة الدفع بعد إصلاح التطبيق."""
    from sqlalchemy import update

    stmt = (
        update(SyncEvent)
        .where(
            SyncEvent.status == SyncEventStatus.FAILED.value,
            SyncEvent.retries >= MAX_SYNC_RETRIES,
        )
        .values(status=SyncEventStatus.PENDING.value, retries=0, last_error=None)
    )
    if table_names:
        stmt = stmt.where(SyncEvent.table_name.in_(sorted(table_names)))
    result = db.execute(stmt)
    db.commit()
    return int(result.rowcount or 0)


def queue_event(db: ORMSession, instance: Any, action: str) -> SyncEvent | None:
    if not _is_tracked(instance):
        return None
    # وقت هذا الحفظ هو معيار «الأحدث يفوز»، حتى للجداول بلا updated_at مثل الجلسات.
    changed_at = now_utc()
    if action != SyncEventAction.DELETE.value and hasattr(instance, "updated_at"):
        try:
            setattr(instance, "updated_at", changed_at)
        except Exception:
            pass
    event = SyncEvent(
        event_id=_generate_event_id(),
        site_id=get_site_id(),
        action=action,
        table_name=instance.__tablename__,
        record_id=_record_pk(instance),
        payload_json=_serialize_record(instance),
        source_updated_at=changed_at if action != SyncEventAction.DELETE.value else _source_timestamp(instance),
    )
    db.add(event)
    return event


def _sale_lines_in_session(session: ORMSession, sale_id: int) -> list[Any]:
    """بنود الفاتورة الحاضرة في الجلسة. لا نستعلم أثناء after_flush حتى لا تُستبدل الكائنات."""
    from modules.sales.models import SaleLine

    found: list[Any] = []
    seen: set[int] = set()
    for obj in list(session.new) + list(session.identity_map.values()):
        if not isinstance(obj, SaleLine) or obj.sale_id != sale_id:
            continue
        marker = id(obj)
        if marker in seen:
            continue
        seen.add(marker)
        found.append(obj)
    return found


def _sale_event_payload(session: ORMSession, instance: Any) -> str:
    """لقطة الفاتورة بعد حصولها على رقم، ومعها البنود حتى لو أُضيفت في نفس الطلب."""
    data = {
        col.name: _serialize_value(getattr(instance, col.name, None))
        for col in instance.__table__.columns
    }
    sale_id = getattr(instance, "id", None)
    if sale_id is None:
        data["lines"] = []
        return json.dumps(data, ensure_ascii=False)
    data["lines"] = [
        {
            "id": line.id,
            "product_id": line.product_id,
            "quantity": _serialize_value(line.quantity),
            "unit_price": _serialize_value(line.unit_price),
            "line_total": _serialize_value(line.line_total),
            "line_note": line.line_note,
        }
        for line in _sale_lines_in_session(session, int(sale_id))
    ]
    return json.dumps(data, ensure_ascii=False)


def _queue_sale_snapshot(session: ORMSession, instance: Any, action: str) -> None:
    if action != SyncEventAction.DELETE.value and getattr(instance, "id", None) is None:
        return
    record_id = _record_pk(instance)
    payload = _sale_event_payload(session, instance)
    changed_at = now_utc()
    held = session.info.setdefault("_sync_sale_events", {})
    target = held.get(record_id)
    if target is not None:
        target.payload_json = payload
        target.source_updated_at = changed_at
        if action == SyncEventAction.INSERT.value:
            target.action = action
        return
    event = SyncEvent(
        event_id=_generate_event_id(),
        site_id=get_site_id(),
        action=action,
        table_name="sales",
        record_id=record_id,
        payload_json=payload,
        source_updated_at=changed_at,
    )
    session.add(event)
    held[record_id] = event


def _before_flush(session: ORMSession, flush_context: Any, instances: Any) -> None:
    if session.info.get("_sync_processing"):
        return
    settings = get_settings()
    if not settings.sync_enabled:
        return
    queued = session.info.setdefault("_sync_queued", set())
    sale_pending: list[Any] = session.info.setdefault("_sync_sale_pending", [])
    sale_inserts: set[int] = session.info.setdefault("_sync_sale_inserts", set())
    insert_pending: list[Any] = session.info.setdefault("_sync_insert_pending", [])
    session.info["_sync_processing"] = True
    try:
        for action, collection in (
            (SyncEventAction.INSERT.value, session.new),
            (SyncEventAction.UPDATE.value, session.dirty),
            (SyncEventAction.DELETE.value, session.deleted),
        ):
            for instance in list(collection):
                table_name = getattr(instance, "__tablename__", None)
                if table_name == "sale_lines" and action != SyncEventAction.DELETE.value:
                    parent = getattr(instance, "sale", None)
                    if parent is None and getattr(instance, "sale_id", None):
                        from modules.sales.models import Sale

                        parent = session.get(Sale, instance.sale_id)
                    if parent is not None and id(parent) not in {id(row) for row in sale_pending}:
                        sale_pending.append(parent)
                    continue
                if not _is_tracked(instance):
                    continue
                if isinstance(
                    instance,
                    (SyncEvent, SyncIncomingEvent, SyncState, SyncRecordMap),
                ):
                    continue
                if table_name == "sales" and action != SyncEventAction.DELETE.value:
                    # قبل الحفظ رقم الفاتورة ما زال فارغاً والبنود لم تُكتب. نلتقطها بعد الحفظ.
                    if id(instance) not in {id(row) for row in sale_pending}:
                        sale_pending.append(instance)
                    if action == SyncEventAction.INSERT.value:
                        sale_inserts.add(id(instance))
                    continue
                if id(instance) in queued:
                    continue
                if action == SyncEventAction.INSERT.value:
                    pk = _record_pk(instance)
                    if pk in ("", "None") or "None" in pk.split(":"):
                        if instance not in insert_pending:
                            insert_pending.append(instance)
                        continue
                queue_event(session, instance, action)
                queued.add(id(instance))
        for instance in list(sale_pending):
            if getattr(instance, "id", None) is None:
                continue
            action = (
                SyncEventAction.INSERT.value
                if id(instance) in sale_inserts
                else SyncEventAction.UPDATE.value
            )
            _queue_sale_snapshot(session, instance, action)
    finally:
        session.info["_sync_processing"] = False


def _after_flush(session: ORMSession, flush_context: Any) -> None:
    pending = session.info.pop("_sync_sale_pending", [])
    inserts = session.info.pop("_sync_sale_inserts", set())
    insert_pending = session.info.pop("_sync_insert_pending", [])
    if session.info.get("_sync_processing"):
        return
    if not pending and not insert_pending:
        return
    settings = get_settings()
    if not settings.sync_enabled:
        return
    session.info["_sync_processing"] = True
    try:
        queued = session.info.setdefault("_sync_queued", set())
        for instance in insert_pending:
            if not _is_tracked(instance):
                continue
            pk = _record_pk(instance)
            if pk in ("", "None") or "None" in pk.split(":"):
                continue
            if id(instance) in queued:
                continue
            queue_event(session, instance, SyncEventAction.INSERT.value)
            queued.add(id(instance))
        for instance in pending:
            action = (
                SyncEventAction.INSERT.value
                if id(instance) in inserts
                else SyncEventAction.UPDATE.value
            )
            _queue_sale_snapshot(session, instance, action)
    finally:
        session.info["_sync_processing"] = False


def _after_commit(session: ORMSession) -> None:
    """بعد حفظ دفعة أو ذمة، أيقظ المزامنة فوراً بدل انتظار الدورة."""
    session.info.pop("_sync_sale_events", None)
    queued = session.info.get("_sync_queued")
    if not queued:
        return
    session.info["_sync_queued"] = set()
    try:
        from modules.sync.scheduler import request_sync_soon

        request_sync_soon()
    except Exception:
        log.exception("sync wake failed")


event.listen(ORMSession, "before_flush", _before_flush)
event.listen(ORMSession, "after_flush", _after_flush)
event.listen(ORMSession, "after_commit", _after_commit)


# =============================================================================
# Helpers for applying remote events
# =============================================================================


def _model_for_table(table_name: str) -> Any | None:
    for cls in Base.registry._class_registry.values():
        if hasattr(cls, "__tablename__") and cls.__tablename__ == table_name:
            return cls
    return None


def _pk_column(model: Any):
    cols = list(model.__table__.primary_key.columns)
    return cols[0] if cols else None


def _cast_pk(value: Any, column: Any) -> Any:
    if value is None:
        return None
    if isinstance(column.type, Integer) or str(value).isdigit():
        try:
            return int(value)
        except Exception:
            pass
    return value


def _get_map(db: ORMSession, site_id: str, table: str, remote_id: str) -> SyncRecordMap | None:
    return db.scalar(
        select(SyncRecordMap).where(
            SyncRecordMap.site_id == site_id,
            SyncRecordMap.table_name == table,
            SyncRecordMap.remote_record_id == str(remote_id),
        )
    )


def _set_map(
    db: ORMSession,
    site_id: str,
    table: str,
    remote_id: str,
    local_id: Any,
) -> None:
    m = _get_map(db, site_id, table, remote_id)
    if m is None:
        m = SyncRecordMap(
            site_id=site_id,
            table_name=table,
            remote_record_id=str(remote_id),
            local_record_id=str(local_id),
        )
        db.add(m)
    else:
        m.local_record_id = str(local_id)


def get_or_create_sync_state(db: ORMSession, site_id: str) -> SyncState:
    state = db.scalar(select(SyncState).where(SyncState.site_id == site_id))
    if state is None:
        state = SyncState(site_id=site_id)
        db.add(state)
    return state


def _map_fk(
    db: ORMSession,
    site_id: str,
    table: str,
    remote_id: Any,
) -> Any | None:
    if remote_id is None:
        return None
    m = _get_map(db, site_id, table, str(remote_id))
    if m is None:
        return None
    return m.local_record_id


def _missing_required_fk(obj: Any) -> str | None:
    """يمنع INSERT بعمود FK إلزامي فارغ بعد تعذّر الربط المحلي."""
    table = getattr(obj, "__table__", None)
    if table is None:
        return None
    for col in table.columns:
        if col.primary_key or col.nullable:
            continue
        if not list(getattr(col, "foreign_keys", None) or []):
            continue
        if getattr(obj, col.name, None) is None:
            return col.name
    return None


def _fk_target_exists(db: ORMSession, column: Any, value: Any) -> bool:
    """True إذا كان قيمة FK تشير لصف موجود (أو لا يوجد قيد FK)."""
    if value is None:
        return True
    fks = list(getattr(column, "foreign_keys", None) or [])
    if not fks:
        return True
    for fk in fks:
        try:
            ref_col = fk.column
            found = db.execute(
                select(ref_col).where(ref_col == value).limit(1)
            ).first()
            if found is not None:
                return True
        except Exception:
            continue
    return False


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return None
    else:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _remote_version(event: SyncIncomingEvent, payload: dict[str, Any] | None = None) -> datetime | None:
    """أحدث طابع زمني معروف للحدث البعيد (source أو updated_at داخل الحمولة)."""
    candidates = [_parse_dt(getattr(event, "source_updated_at", None))]
    if payload:
        candidates.append(_parse_dt(payload.get("updated_at")))
    values = [c for c in candidates if c is not None]
    return max(values) if values else None


def _local_version(db: ORMSession | None, obj: Any) -> datetime | None:
    """آخر وقت معروف للصف: updated_at، ثم آخر حدث محلي، ثم الإنشاء أو التسوية."""
    candidates: list[datetime] = []
    for attr in ("updated_at", "modified_at"):
        parsed = _parse_dt(getattr(obj, attr, None))
        if parsed is not None:
            candidates.append(parsed)
    if candidates:
        if getattr(obj, "is_settled", False):
            settled = _parse_dt(getattr(obj, "settled_at", None))
            if settled is not None:
                candidates.append(settled)
        closed = _parse_dt(getattr(obj, "closed_at", None))
        if closed is not None:
            candidates.append(closed)
        return max(candidates)

    for attr in ("closed_at", "check_out", "check_in"):
        parsed = _parse_dt(getattr(obj, attr, None))
        if parsed is not None:
            candidates.append(parsed)
    if getattr(obj, "is_settled", False):
        settled = _parse_dt(getattr(obj, "settled_at", None))
        if settled is not None:
            candidates.append(settled)
    table = getattr(obj, "__tablename__", None)
    pk = getattr(obj, "id", None)
    if db is not None and table and pk is not None:
        latest = db.scalar(
            select(SyncEvent.source_updated_at)
            .where(
                SyncEvent.table_name == table,
                SyncEvent.record_id == str(pk),
            )
            .order_by(SyncEvent.id.desc())
            .limit(1)
        )
        parsed = _parse_dt(latest)
        if parsed is not None:
            candidates.append(parsed)
    if candidates:
        return max(candidates)
    created = _parse_dt(getattr(obj, "created_at", None))
    return created


def _incoming_is_stale(
    obj: Any,
    event: SyncIncomingEvent,
    payload: dict[str, Any] | None = None,
    db: ORMSession | None = None,
) -> bool:
    """الأحدث يفوز: تخطّي الحدث إن كان الصف المحلي أحدث أو بنفس الوقت."""
    local = _local_version(db, obj)
    remote = _remote_version(event, payload)
    if local is None or remote is None:
        return False
    return local >= remote


def _as_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _ensure_sale_for_room_charge(
    db: ORMSession,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """قيد شقة من اللايف قد يشير لفاتورة غير موجودة محلياً (مطعم/مغسلة على السحابة)."""
    remote_sale = payload.get("sale_id")
    if remote_sale is None:
        return payload
    from modules.sales.models import Sale, SaleSource, SaleStatus

    mapped = _map_fk(db, event.site_id, "sales", remote_sale)
    sale = db.get(Sale, int(mapped)) if mapped is not None else None
    if sale is None:
        try:
            sale = db.get(Sale, int(remote_sale))
        except (TypeError, ValueError):
            sale = None
    if sale is None:
        ext = f"{event.site_id}:sale:{remote_sale}"
        sale = db.scalar(select(Sale).where(Sale.external_order_id == ext))
    if sale is None:
        total = (
            _as_decimal(payload.get("guest_amount"))
            + _as_decimal(payload.get("company_amount"))
            + _as_decimal(payload.get("amount"))
        )
        sale = Sale(
            status=SaleStatus.COMPLETED,
            total=total,
            source=SaleSource.ONLINE,
            external_order_id=f"{event.site_id}:sale:{remote_sale}",
        )
        db.add(sale)
        db.flush()
    _set_map(db, event.site_id, "sales", str(remote_sale), sale.id)
    updated = dict(payload)
    updated["sale_id"] = sale.id
    return updated


def _prepare_room_charge_payload(
    db: ORMSession,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """اربط قيد اللايف بالشقة والحجز المحليين عبر الرقم والمرجع لا عبر رقم الصف فقط."""
    prepared = _ensure_sale_for_room_charge(db, event, payload)
    from modules.hotel.booking_models import HotelBooking
    from modules.hotel.models import HotelRoom

    room = None
    remote_room = prepared.get("room_id")
    mapped_room = _map_fk(db, event.site_id, "hotel_rooms", remote_room)
    if mapped_room is not None:
        try:
            room = db.get(HotelRoom, int(mapped_room))
        except (TypeError, ValueError):
            room = None
    if room is None and remote_room is not None:
        try:
            room = db.get(HotelRoom, int(remote_room))
        except (TypeError, ValueError):
            room = None
    number = str(prepared.get("room_number") or "").strip()
    if room is None and number:
        room = db.scalar(select(HotelRoom).where(HotelRoom.number == number))
    if room is not None:
        prepared = dict(prepared)
        prepared["room_id"] = room.id
        if remote_room is not None:
            _set_map(db, event.site_id, "hotel_rooms", str(remote_room), room.id)

    reference = str(prepared.get("booking_reference") or "").strip()
    booking = None
    if reference:
        booking = db.scalar(select(HotelBooking).where(HotelBooking.reference == reference))
    if booking is not None and (room is None or int(booking.room_id or 0) == int(room.id)):
        from modules.hotel.booking_models import BookingStatus
        from modules.hotel.room_charge_admin import datetime_in_stay_window

        # حجز مغادر: اربط فقط إن كان وقت القيد داخل نافذة الإقامة (مزامنة تاريخية)
        status = getattr(booking, "booking_status", None)
        if status == BookingStatus.CHECKED_IN:
            prepared = dict(prepared)
            prepared["booking_id"] = booking.id
        else:
            when = prepared.get("created_at")
            at = when if isinstance(when, datetime) else None
            if at is not None and datetime_in_stay_window(at, booking):
                prepared = dict(prepared)
                prepared["booking_id"] = booking.id
            # وإلا اترك booking_id للربط لاحقاً عبر CHECKED_IN فقط
    return prepared


def _bind_room_charge_to_stay(db: ORMSession, obj: Any) -> None:
    """إن لم يُطابق رقم الحجز البعيد، ألصق الوجبة بنزيل الشقة حتى تظهر قبل المغادرة."""
    room_id = getattr(obj, "room_id", None)
    if room_id is None:
        return
    from modules.hotel.booking_models import BookingStatus, HotelBooking
    from modules.hotel.room_charge_admin import (
        charge_in_stay_window,
        room_charge_was_explicitly_detached,
    )

    if room_charge_was_explicitly_detached(obj):
        obj.booking_id = None
        return

    current = None
    if getattr(obj, "booking_id", None):
        try:
            current = db.get(HotelBooking, int(obj.booking_id))
        except (TypeError, ValueError):
            current = None
    if current is not None and int(current.room_id or 0) == int(room_id):
        # لا تُبقِ ربطاً بحجز مغادر خارج نافذة الإقامة (يمنع إعادة لصق وجبات بعد المغادرة)
        if getattr(current, "booking_status", None) == BookingStatus.CHECKED_OUT:
            try:
                if not charge_in_stay_window(obj, current):
                    obj.booking_id = None
                else:
                    return
            except Exception:  # noqa: BLE001
                return
        else:
            return
    open_stay = db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == int(room_id),
            HotelBooking.booking_status == BookingStatus.CHECKED_IN,
        )
        .order_by(HotelBooking.id.desc())
    )
    if open_stay is not None:
        obj.booking_id = open_stay.id
        return
    # لا ربط بتاريخ فقط على حجز مغادر — ذلك كان يلصق وجبات يوم المغادرة بعد الإخلاء
    when = getattr(obj, "created_at", None)
    day = when.date() if isinstance(when, datetime) else now_utc().date()
    stay = db.scalar(
        select(HotelBooking)
        .where(
            HotelBooking.room_id == int(room_id),
            HotelBooking.booking_status.in_(
                (BookingStatus.CONFIRMED, BookingStatus.CHECKED_IN)
            ),
            HotelBooking.check_in <= day,
            HotelBooking.check_out >= day,
        )
        .order_by(HotelBooking.id.desc())
    )
    if stay is not None:
        obj.booking_id = stay.id


_USER_FK_USERNAME_KEYS = {
    "user_id": "user_username",
    "closed_by_id": "closed_by_username",
    "treasury_handoff_by_id": "treasury_handoff_username",
}


def _resolve_user_fk(
    db: ORMSession,
    site_id: str,
    raw_id: Any,
    *,
    username: Any = None,
) -> Any | None:
    """يربط مستخدماً بعيداً: الخريطة، ثم نفس الرقم إن وُجد، ثم اسم المستخدم، ثم أول مستخدم نشط."""
    from modules.authz.models import User

    if raw_id is not None and str(raw_id) not in ("", "None"):
        mapped = _map_fk(db, site_id, "users", raw_id)
        if mapped is not None:
            try:
                found = db.get(User, int(mapped))
            except (TypeError, ValueError):
                found = None
            if found is not None:
                return found.id
        try:
            found = db.get(User, int(raw_id))
        except (TypeError, ValueError):
            found = None
        if found is not None:
            _set_map(db, site_id, "users", str(raw_id), found.id)
            return found.id
    uname = str(username or "").strip()
    if uname:
        found = db.scalar(select(User).where(User.username == uname))
        if found is not None:
            if raw_id is not None and str(raw_id) not in ("", "None"):
                _set_map(db, site_id, "users", str(raw_id), found.id)
            return found.id
    fallback = db.scalar(select(User).where(User.is_active.is_(True)).order_by(User.id).limit(1))
    if fallback is None:
        fallback = db.scalar(select(User).order_by(User.id).limit(1))
    if fallback is not None and raw_id is not None and str(raw_id) not in ("", "None"):
        _set_map(db, site_id, "users", str(raw_id), fallback.id)
    return fallback.id if fallback is not None else None


def _apply_columns(
    db: ORMSession,
    obj: Any,
    payload: dict[str, Any],
    site_id: str,
    table: str,
) -> None:
    for col in obj.__table__.columns:
        if col.primary_key:
            continue
        if col.name not in payload and col.name not in _USER_FK_USERNAME_KEYS:
            continue
        value = payload.get(col.name)
        hint = _FK_TABLE_HINTS.get((table, col.name))
        if hint is not None and value is not None:
            mapped = _map_fk(db, site_id, hint, value)
            if mapped is not None:
                value = mapped
        elif col.name in (
            "parent_id",
            "kitchen_department_id",
            "kitchen_section_id",
            "sales_warehouse_id",
        ):
            mapped = _map_fk(db, site_id, "kitchen_departments", value)
            if mapped is None:
                mapped = _map_fk(db, site_id, "kitchen_sections", value)
            if mapped is None:
                mapped = _map_fk(db, site_id, "warehouses", value)
            if mapped is not None:
                value = mapped
        if col.name in _USER_FK_USERNAME_KEYS:
            resolved = _resolve_user_fk(
                db,
                site_id,
                value,
                username=payload.get(_USER_FK_USERNAME_KEYS[col.name]),
            )
            if resolved is not None:
                value = resolved
            elif not col.nullable:
                continue
        if value is None and not col.nullable:
            continue
        if isinstance(value, str):
            py_type = None
            try:
                py_type = col.type.python_type
            except Exception:
                py_type = None
            if py_type is datetime or col.name.endswith("_at") or col.name in (
                "check_in",
                "check_out",
            ):
                try:
                    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except Exception:
                    pass
            elif py_type is date or col.name.endswith("_date"):
                try:
                    value = date.fromisoformat(value[:10])
                except Exception:
                    pass
        # وردية/حجوزات غير موجودة محلياً — لا تكسر المزامنة كلها
        if value is not None and not _fk_target_exists(db, col, value):
            if col.name in _USER_FK_USERNAME_KEYS:
                resolved = _resolve_user_fk(
                    db,
                    site_id,
                    value,
                    username=payload.get(_USER_FK_USERNAME_KEYS[col.name]),
                )
                if resolved is not None:
                    value = resolved
                elif col.nullable:
                    value = None
                else:
                    continue
            elif col.nullable:
                value = None
            else:
                continue
        setattr(obj, col.name, value)


def apply_room_price_only(db: ORMSession, event: SyncIncomingEvent) -> tuple[bool, str]:
    """من لقطة جماعية للشقق: حدّث السعر فقط دون بقية الحقول حتى لا تُمسح الحالة المحلية."""
    from modules.hotel.models import HotelRoom

    try:
        payload = json.loads(event.payload_json)
    except Exception as exc:
        return False, f"invalid payload json: {exc}"
    number = str(payload.get("number") or "").strip()
    if not number:
        return True, "skipped burst room without number"
    room = db.scalar(select(HotelRoom).where(HotelRoom.number == number))
    if room is None:
        return True, "skipped burst room missing locally"
    if payload.get("nightly_price") is not None:
        room.nightly_price = _as_decimal(payload.get("nightly_price"))
    if payload.get("room_type_id") is not None:
        try:
            room.room_type_id = int(payload["room_type_id"])
        except (TypeError, ValueError):
            pass
    if hasattr(room, "updated_at"):
        try:
            room.updated_at = now_utc()
        except Exception:
            pass
    remote_id = payload.get("id") or event.record_id
    if remote_id is not None and str(remote_id) not in ("", "None"):
        _set_map(db, event.site_id, "hotel_rooms", str(remote_id), room.id)
    return True, "applied room price from burst"


def _resolve_payment_method_id(
    db: ORMSession,
    site_id: str,
    raw_id: Any,
    name: Any,
) -> int | None:
    """يربط محفظة الأونلاين بالمحفظة المحلية: الخريطة، ثم الاسم، ثم نفس الرقم."""
    from modules.payments.models import PaymentMethod

    mapped = _map_fk(db, site_id, "payment_methods", raw_id)
    if mapped is not None:
        try:
            if db.get(PaymentMethod, int(mapped)) is not None:
                return int(mapped)
        except (TypeError, ValueError):
            pass
    label = str(name or "").strip()
    if label:
        found = db.scalar(select(PaymentMethod).where(PaymentMethod.name_ar == label))
        if found is not None:
            return int(found.id)
    try:
        raw = int(raw_id)
    except (TypeError, ValueError):
        return None
    if db.get(PaymentMethod, raw) is not None:
        return raw
    return None


def _prepare_purchase_money_payload(
    db: ORMSession,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """يثبت محفظة الشراء أو المصروف قبل الكتابة. بلا محفظة لا يُحفظ قيد ناقص."""
    prepared = dict(payload)
    method_id = _resolve_payment_method_id(
        db,
        event.site_id,
        prepared.get("payment_method_id"),
        prepared.get("payment_method_name"),
    )
    if method_id is None:
        return None, "skipped purchase without a local payment method"
    prepared["payment_method_id"] = method_id
    return prepared, None


def _prepare_transfer_payload(
    db: ORMSession,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    prepared = dict(payload)
    source_id = _resolve_payment_method_id(
        db,
        event.site_id,
        prepared.get("from_payment_method_id"),
        prepared.get("from_method_name"),
    )
    target_id = _resolve_payment_method_id(
        db,
        event.site_id,
        prepared.get("to_payment_method_id"),
        prepared.get("to_method_name"),
    )
    if source_id is None or target_id is None:
        return None, "skipped transfer without local wallets"
    prepared["from_payment_method_id"] = source_id
    prepared["to_payment_method_id"] = target_id
    return prepared, None


def _prepare_attendance_payload(
    db: ORMSession,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    from modules.hr.models import Employee

    prepared = dict(payload)
    raw = prepared.get("employee_id")
    mapped = _map_fk(db, event.site_id, "hr_employees", raw)
    employee = None
    for candidate in (mapped, raw):
        if employee is not None or candidate is None:
            continue
        try:
            employee = db.get(Employee, int(candidate))
        except (TypeError, ValueError):
            employee = None
    if employee is None:
        label = str(prepared.get("employee_name") or "").strip()
        if label:
            employee = db.scalar(select(Employee).where(Employee.full_name_ar == label))
    if employee is None:
        return None, "skipped attendance without a local employee"
    prepared["employee_id"] = int(employee.id)
    return prepared, None


def _receive_synced_purchase_line(db: ORMSession, line: Any) -> None:
    """يزيد المخزون مرة واحدة عند وصول بند شراء من السيرفر الآخر."""
    product_id = getattr(line, "product_id", None)
    purchase_id = getattr(line, "purchase_id", None)
    if product_id is None or purchase_id is None:
        return
    from modules.payments.models import Purchase, PurchaseKind

    purchase = db.get(Purchase, int(purchase_id))
    if purchase is None:
        return
    kind = getattr(purchase.kind, "value", purchase.kind)
    if str(kind) != PurchaseKind.INVENTORY.value:
        return
    from modules.inventory.models import StockMovement, StockMovementType

    marker = f"sync-purchase-line:{int(line.id)}"
    already = db.scalar(
        select(StockMovement.id).where(StockMovement.note == marker).limit(1)
    )
    if already is not None:
        return
    from modules.catalog.models import Product
    from modules.inventory.lots import create_lot_for_purchase_line, receipt_batch_no_for_purchase
    from modules.inventory.service import apply_movement, get_main_warehouse

    product = db.get(Product, int(product_id))
    if product is None:
        return
    warehouse_id = getattr(purchase, "warehouse_id", None)
    if warehouse_id is None:
        warehouse_id = get_main_warehouse(db).id
        purchase.warehouse_id = warehouse_id
    if not getattr(purchase, "receipt_batch_no", None):
        purchase.receipt_batch_no = receipt_batch_no_for_purchase(int(purchase.id))
    qty = Decimal(str(line.quantity or 0))
    if qty <= 0:
        return
    try:
        create_lot_for_purchase_line(
            db,
            purchase=purchase,
            line=line,
            product=product,
            warehouse_id=int(warehouse_id),
            line_index=1,
            production_date=getattr(line, "production_date", None),
            expiry_date=getattr(line, "expiry_date", None),
        )
    except Exception:
        log.exception("sync purchase lot skipped for line %s", getattr(line, "id", None))
    apply_movement(
        db,
        product_id=int(product_id),
        quantity_delta=qty,
        movement_type=StockMovementType.PURCHASE,
        user_id=None,
        warehouse_id=int(warehouse_id),
        purchase_id=int(purchase.id),
        note=marker,
    )


def _booking_reference(value: Any) -> str:
    return str(value or "").strip()


def _booking_receipts_net(db: ORMSession, booking_id: int) -> Decimal:
    """صافي إيصالات الحجز المحلية بعد الإرجاعات."""
    from modules.hotel.booking_models import HotelBookingPayment, HotelBookingPaymentRefund

    payments = list(
        db.scalars(
            select(HotelBookingPayment).where(HotelBookingPayment.booking_id == int(booking_id))
        ).all()
    )
    total = Decimal("0")
    for pay in payments:
        if bool(getattr(pay, "is_refunded", False)):
            continue
        amount = _as_decimal(getattr(pay, "amount", 0))
        refunded = Decimal("0")
        refund_rows = list(
            db.scalars(
                select(HotelBookingPaymentRefund).where(
                    HotelBookingPaymentRefund.payment_id == int(pay.id)
                )
            ).all()
        )
        for refund in refund_rows:
            refunded += _as_decimal(getattr(refund, "amount", 0))
        net = amount - refunded
        if net > 0:
            total += net
    return total.quantize(Decimal("0.001"))


def _raise_booking_paid_to_local_receipts(db: ORMSession, booking: Any) -> None:
    """لا تخفّض مدفوع الحجز دون إيصالات القبض المحفوظة محلياً."""
    booking_id = getattr(booking, "id", None)
    if booking_id is None:
        return
    floor = _booking_receipts_net(db, int(booking_id))
    current = _as_decimal(getattr(booking, "paid_amount", 0))
    if floor > current:
        booking.paid_amount = floor


def _resolve_incoming_hotel_booking(
    db: ORMSession,
    model: Any,
    *,
    mapped_obj: Any,
    payload: dict[str, Any],
    lookup_id: Any,
    pk_col: Any,
) -> tuple[Any, bool, bool]:
    """يطابق الحجز بالمرجع. رقم الصف وحده لا يكفي إن اختلف المرجع.

    يرجع (الصف، موجود مسبقاً، تعارض رقم مع حجز محلي آخر).
    """
    remote_ref = _booking_reference(payload.get("reference"))
    by_ref = None
    if remote_ref:
        with db.no_autoflush:
            by_ref = db.scalar(select(model).where(model.reference == remote_ref))
    if by_ref is not None:
        return by_ref, True, False

    candidates = []
    if mapped_obj is not None:
        candidates.append(mapped_obj)
    if lookup_id is not None and pk_col is not None:
        pk_obj = db.get(model, _cast_pk(lookup_id, pk_col))
        if pk_obj is not None and pk_obj not in candidates:
            candidates.append(pk_obj)
    for cand in candidates:
        local_ref = _booking_reference(getattr(cand, "reference", None))
        if remote_ref and local_ref and local_ref != remote_ref:
            return None, False, True
        return cand, True, False
    return None, False, False


def apply_generic_event(db: ORMSession, event: SyncIncomingEvent) -> tuple[bool, str]:
    model = _model_for_table(event.table_name)
    if model is None:
        return False, f"unknown table {event.table_name}"

    try:
        payload = json.loads(event.payload_json)
    except Exception as exc:
        return False, f"invalid payload json: {exc}"

    # قبل إضافة القيد: إنشاء فاتورة اللايف وربطه بالشقة. flush هنا لا يجب أن يكتب قيداً فارغاً.
    if event.table_name == "hotel_room_charges":
        payload = _prepare_room_charge_payload(db, event, payload)

    pk_col = _pk_column(model)
    remote_id = payload.get(pk_col.name) if pk_col is not None else event.record_id
    if remote_id is None or str(remote_id) in ("", "None"):
        remote_id = event.record_id
    lookup_id = remote_id
    if remote_id is None or str(remote_id) in ("", "None"):
        # قيود اللايف أحياناً بلا مفتاح. كل حدث يُحفظ لوحده حتى لا يكتب فوق قيد آخر.
        remote_id = event.event_id
        lookup_id = None

    m = _get_map(db, event.site_id, event.table_name, str(remote_id))
    booking_id_collision = False

    if event.action == SyncEventAction.DELETE.value:
        if event.table_name in _LOCAL_PROTECTED_TABLES:
            return True, "skipped remote delete; local row kept"
        target_id = m.local_record_id if m else str(remote_id)
        obj = (
            db.get(model, _cast_pk(target_id, pk_col))
            if pk_col is not None and target_id is not None
            else None
        )
        if obj is not None:
            db.delete(obj)
        if m:
            db.delete(m)
        return True, "deleted"

    if event.table_name in ("purchases", "purchase_payments"):
        payload, skip = _prepare_purchase_money_payload(db, event, payload)
        if skip:
            return True, skip
    if event.table_name == "payment_transfers":
        payload, skip = _prepare_transfer_payload(db, event, payload)
        if skip:
            return True, skip
    if event.table_name == "hr_attendance":
        payload, skip = _prepare_attendance_payload(db, event, payload)
        if skip:
            return True, skip

    if m:
        obj = db.get(model, _cast_pk(m.local_record_id, pk_col)) if pk_col is not None else None
    else:
        obj = None

    found_existing = obj is not None
    if event.table_name == "hotel_bookings":
        obj, found_existing, booking_id_collision = _resolve_incoming_hotel_booking(
            db,
            model,
            mapped_obj=obj,
            payload=payload,
            lookup_id=lookup_id,
            pk_col=pk_col,
        )
    if (
        obj is None
        and event.table_name == "hotel_room_charges"
        and payload.get("sale_id") is not None
    ):
        # قيد قديم بلا مفتاح يُعاد إدراجه فيصطدم بقيد الفاتورة الموجود ويُسقط الطلب كله.
        from modules.hotel.models import RoomCharge

        try:
            sale_key = int(payload["sale_id"])
        except (TypeError, ValueError):
            sale_key = None
        if sale_key is not None:
            with db.no_autoflush:
                obj = db.scalar(select(RoomCharge).where(RoomCharge.sale_id == sale_key))
            found_existing = obj is not None
    if event.table_name == "hotel_rooms" and str(payload.get("number") or "").strip():
        number = str(payload["number"]).strip()
        if obj is None or str(getattr(obj, "number", "") or "") != number:
            by_number = db.scalar(select(model).where(model.number == number))
            if by_number is not None:
                obj = by_number
                found_existing = True
    if obj is None and event.table_name == "customers" and str(payload.get("phone") or "").strip():
        by_phone = db.scalar(
            select(model).where(model.phone == str(payload["phone"]).strip())
        )
        if by_phone is not None:
            obj = by_phone
            found_existing = True
    if obj is None:
        # محاولة إنشاء باستخدام نفس المعرّف إن كان متاحاً
        if not booking_id_collision:
            obj = (
                db.get(model, _cast_pk(lookup_id, pk_col))
                if pk_col is not None and lookup_id is not None
                else None
            )
            found_existing = obj is not None
        if obj is None:
            obj = model()
            if (
                not booking_id_collision
                and pk_col is not None
                and payload.get(pk_col.name) is not None
            ):
                casted = _cast_pk(payload[pk_col.name], pk_col)
                if db.get(model, casted) is None:
                    setattr(obj, pk_col.name, casted)
            db.add(obj)

    # الأحدث زمناً يفوز في الاتجاهين، بما فيها الحجوزات والشقق والوجبات.
    is_bootstrap = (event.site_id or "") == "desktop-bootstrap"
    if found_existing and not is_bootstrap and _incoming_is_stale(obj, event, payload, db):
        return True, "skipped stale remote event"

    if (
        event.table_name == "customers"
        and not found_existing
        and not str(payload.get("phone") or "").strip()
    ):
        payload = dict(payload)
        payload["phone"] = f"sync-{remote_id}"[:40]
        # يُكتب قبل أي استعلام حتى لا يحفظ autoflush عميلاً بلا هاتف
        obj.phone = payload["phone"]

    # هاتف عميل مكرر محلياً على صف آخر — لا تكسر المزامنة
    if event.table_name == "customers" and payload.get("phone"):
        phone = str(payload.get("phone") or "").strip()
        if phone and pk_col is not None:
            local_pk = getattr(obj, pk_col.name, None)
            phone_stmt = select(model).where(model.phone == phone)
            if local_pk is not None:
                phone_stmt = phone_stmt.where(model.id != local_pk)
            with db.no_autoflush:
                clash = db.scalar(phone_stmt)
            if clash is not None:
                payload = dict(payload)
                payload["phone"] = f"sync-{remote_id}-{str(event.event_id)[:8]}"[:40]
                obj.phone = payload["phone"]

    if event.table_name in ("purchase_lines", "purchase_payments"):
        parent_raw = _map_fk(db, event.site_id, "purchases", payload.get("purchase_id"))
        if parent_raw is None:
            parent_raw = payload.get("purchase_id")
        from modules.payments.models import Purchase

        try:
            parent_ok = db.get(Purchase, int(parent_raw)) is not None
            parent_id = int(parent_raw)
        except (TypeError, ValueError):
            parent_ok = False
            parent_id = None
        if not parent_ok:
            if obj in db:
                db.expunge(obj)
            return False, "skipped purchase child without local purchase"
        payload = dict(payload)
        payload["purchase_id"] = parent_id

    _apply_columns(db, obj, payload, event.site_id, event.table_name)
    if event.table_name == "hotel_bookings":
        db.flush()
        _raise_booking_paid_to_local_receipts(db, obj)
    missing_fk = _missing_required_fk(obj)
    if missing_fk and not found_existing:
        if obj in db:
            db.expunge(obj)
        return False, f"skipped {event.table_name} missing {missing_fk}"
    if event.table_name == "purchase_lines" and not found_existing:
        db.flush()
        _receive_synced_purchase_line(db, obj)
    if event.table_name == "hotel_room_charges":
        _bind_room_charge_to_stay(db, obj)
        if not found_existing and (
            getattr(obj, "sale_id", None) is None or getattr(obj, "room_id", None) is None
        ):
            db.expunge(obj)
            return False, "skipped room charge without local sale or room"
    db.flush()

    pk_val = getattr(obj, pk_col.name) if pk_col is not None else remote_id
    _set_map(db, event.site_id, event.table_name, str(remote_id), pk_val)
    return True, f"applied {event.action}"


def _find_existing_sale(db: ORMSession, event: SyncIncomingEvent, record_id: str):
    from modules.sales.models import Sale

    external_order_id = f"{event.site_id}:{record_id}"
    existing = db.scalar(select(Sale).where(Sale.external_order_id == external_order_id))
    if existing is not None:
        return existing
    mapped = _get_map(db, event.site_id, "sales", record_id)
    if mapped is not None:
        try:
            existing = db.get(Sale, int(mapped.local_record_id))
        except (TypeError, ValueError):
            existing = None
        if existing is not None:
            return existing
    try:
        return db.get(Sale, int(record_id))
    except (TypeError, ValueError):
        return None


def _existing_sale_matches_payload(sale: Any, payload: dict[str, Any]) -> bool:
    """إعادة نفس اللقطة لا تُعيد كتابة الفاتورة ولا المخزون."""
    if payload.get("total") is not None:
        if _as_decimal(getattr(sale, "total", 0)) != _as_decimal(payload.get("total")):
            return False
    lines = payload.get("lines") or payload.get("sale_lines") or []
    if not lines:
        return True
    current = list(getattr(sale, "lines", []) or [])
    if len(current) != len(lines):
        return False
    by_id = {int(line.id): line for line in current}
    unused = list(current)
    for raw in lines:
        if not isinstance(raw, dict):
            return False
        line = None
        if raw.get("id") is not None:
            try:
                line = by_id.get(int(raw["id"]))
            except (TypeError, ValueError):
                line = None
        if line is None and raw.get("product_id") is not None:
            try:
                pid = int(raw["product_id"])
            except (TypeError, ValueError):
                return False
            for cand in unused:
                if int(cand.product_id) == pid:
                    line = cand
                    break
        if line is None:
            return False
        if line in unused:
            unused.remove(line)
        if raw.get("quantity") is not None and _as_decimal(line.quantity) != _as_decimal(
            raw.get("quantity")
        ):
            return False
        if raw.get("unit_price") is not None and _as_decimal(line.unit_price) != _as_decimal(
            raw.get("unit_price")
        ):
            return False
        if raw.get("line_total") is not None and _as_decimal(line.line_total) != _as_decimal(
            raw.get("line_total")
        ):
            return False
    return not unused


def _apply_existing_sale_update(
    db: ORMSession,
    sale: Any,
    event: SyncIncomingEvent,
    payload: dict[str, Any],
    record_id: str,
) -> tuple[bool, str]:
    """يحدّث مبلغ فاتورة موجودة إذا كان الحدث أحدث. لا ينشئ فاتورة ثانية ولا يلمس المخزون."""
    if _incoming_is_stale(sale, event, payload, db):
        _set_map(db, event.site_id, "sales", record_id, sale.id)
        return True, f"skipped stale sale {sale.id}"
    if _existing_sale_matches_payload(sale, payload):
        _set_map(db, event.site_id, "sales", record_id, sale.id)
        return True, f"sale {sale.id} already"

    lines = payload.get("lines") or payload.get("sale_lines") or []
    by_id = {int(line.id): line for line in list(getattr(sale, "lines", []) or [])}
    for raw in lines:
        if not isinstance(raw, dict) or raw.get("id") is None:
            continue
        try:
            line = by_id.get(int(raw["id"]))
        except (TypeError, ValueError):
            line = None
        if line is None:
            continue
        if raw.get("quantity") is not None:
            line.quantity = _as_decimal(raw.get("quantity"))
        if raw.get("unit_price") is not None:
            line.unit_price = _as_decimal(raw.get("unit_price"))
        if raw.get("line_total") is not None:
            line.line_total = _as_decimal(raw.get("line_total"))
    if payload.get("total") is not None:
        sale.total = _as_decimal(payload.get("total"))
    remote = _remote_version(event, payload)
    if remote is not None and hasattr(sale, "updated_at"):
        sale.updated_at = remote
    _set_map(db, event.site_id, "sales", record_id, sale.id)
    return True, f"sale {sale.id} updated"


def apply_sale_event(db: ORMSession, event: SyncIncomingEvent) -> tuple[bool, str]:
    try:
        payload = json.loads(event.payload_json)
    except Exception as exc:
        return False, f"invalid payload json: {exc}"

    record_id = str(event.record_id or "").strip()
    if record_id in ("", "None", "null"):
        # لقطة أُرسلت قبل أن تحصل الفاتورة على رقم. التحديث التالي يحمل البنود.
        return True, "skipped sale without id"

    lines = payload.get("lines") or payload.get("sale_lines")
    existing = _find_existing_sale(db, event, record_id)
    if existing is not None:
        return _apply_existing_sale_update(db, existing, event, payload, record_id)
    if not lines:
        return True, "skipped sale without lines"

    mapped_lines = []
    for line in lines:
        product_id = line.get("product_id") if isinstance(line, dict) else line[0]
        qty = line.get("quantity") if isinstance(line, dict) else line[1]
        mapped_product = _map_fk(db, event.site_id, "products", product_id)
        if mapped_product is None:
            # نفس المعرّف إن وُجد المنتج محلياً (نسخ متطابقة / أول مزامنة)
            mapped_product = product_id
        mapped_lines.append((int(mapped_product), Decimal(str(qty))))

    external_order_id = f"{event.site_id}:{record_id}"
    try:
        sale = create_online_sale_completed(
            db,
            external_order_id=external_order_id,
            lines=mapped_lines,
            user_id=None,
        )
        _set_map(db, event.site_id, "sales", record_id, sale.id)
        try:
            from modules.kds.service import create_tickets_for_sale

            create_tickets_for_sale(db, int(sale.id))
        except Exception:
            log.warning("kitchen ticket for synced sale %s failed", sale.id, exc_info=True)
    except SalesError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"sale apply failed: {exc}"
    return True, f"sale {sale.id} created"


def apply_remote_event(db: ORMSession, event: SyncIncomingEvent) -> tuple[bool, str]:
    previous = bool(db.info.get("_sync_processing"))
    db.info["_sync_processing"] = True
    try:
        if event.table_name == "sale_payments":
            # دفعات نقاط البيع من اللايف غالباً بلا طريقة دفع محلية وتُفشل الصفحة كلها.
            # رصيد المطعم/المغسلة يصل عبر hotel_room_charges.
            return True, "skipped remote sale payment; folio uses room charges"
        if event.table_name == "sales":
            if event.action == SyncEventAction.DELETE.value:
                return True, "sales delete skipped"
            return apply_sale_event(db, event)
        if event.table_name == "sale_payments" and event.action != SyncEventAction.INSERT.value:
            return True, "sale_payments update/delete skipped"
        if event.table_name in TRACKED_TABLES:
            return apply_generic_event(db, event)
        return False, f"unsupported table {event.table_name}"
    finally:
        db.info["_sync_processing"] = previous


def retry_unapplied_incoming_events(db: ORMSession, limit: int = 200) -> int:
    """يعيد تطبيق أحداث واردة لم تُطبَّق بعد وصول الصف الأب."""
    rows = list(
        db.scalars(
            select(SyncIncomingEvent)
            .where(SyncIncomingEvent.applied_at.is_(None))
            .order_by(SyncIncomingEvent.id)
            .limit(limit)
        ).all()
    )
    applied = 0
    previous = bool(db.info.get("_sync_processing"))
    db.info["_sync_processing"] = True
    try:
        for ev in rows:
            try:
                with db.begin_nested():
                    ok, msg = apply_remote_event(db, ev)
                    if ok:
                        ev.applied_at = datetime.now(timezone.utc)
                        ev.error = None
                        applied += 1
                    else:
                        ev.error = (msg or "")[:500]
                    db.flush()
            except Exception as exc:  # noqa: BLE001
                ev.error = str(exc)[:500]
                log.warning("retry incoming %s failed: %s", ev.event_id, exc)
    finally:
        db.info["_sync_processing"] = previous
    return applied


def replay_unlinked_room_charges(db: ORMSession, limit: int = 80) -> int:
    """يعيد ربط وجبات وصلت ولم تُلصق بحجز الشقة. لوحة الشقق تُدفع من المحلي."""
    if not hasattr(db, "scalars"):
        return 0
    from modules.hotel.models import RoomCharge

    rows = list(
        db.scalars(
            select(SyncIncomingEvent)
            .where(SyncIncomingEvent.table_name == "hotel_room_charges")
            .order_by(SyncIncomingEvent.id.desc())
            .limit(limit)
        ).all()
    )
    linked = 0
    for ev in rows:
        remote_id = ev.record_id if ev.record_id not in (None, "", "None") else ev.event_id
        mapped = _get_map(db, ev.site_id, ev.table_name, str(remote_id))
        if ev.table_name == "hotel_room_charges" and mapped is not None:
            try:
                existing = db.get(RoomCharge, int(mapped.local_record_id))
            except (TypeError, ValueError):
                existing = None
            if existing is not None and existing.booking_id is not None:
                continue
        try:
            with db.begin_nested():
                ok, msg = apply_remote_event(db, ev)
            if ok and str(msg).startswith("applied"):
                linked += 1
        except Exception as exc:
            log.warning("replay room charge %s failed: %s", ev.event_id, exc)
    return linked


# =============================================================================
# Local queue management
# =============================================================================


def _pending_filter():
    from sqlalchemy import and_, or_

    return or_(
        SyncEvent.status == SyncEventStatus.PENDING.value,
        and_(
            SyncEvent.status == SyncEventStatus.FAILED.value,
            SyncEvent.retries < MAX_SYNC_RETRIES,
        ),
    )


def count_pending_events(db: ORMSession) -> int:
    """عدّ سريع للأحداث المعلّقة بدون تحميل الصفوف."""
    from sqlalchemy import func

    return int(
        db.scalar(select(func.count()).select_from(SyncEvent).where(_pending_filter()))
        or 0
    )


def get_pending_events(db: ORMSession, limit: int = 100) -> list[SyncEvent]:
    """أحداث معلّقة. الوجبات والحجوزات والشقق تُدفع قبل بقية الصف."""
    priority = case(
        (SyncEvent.table_name.in_(_DEBT_TABLES), 0),
        (SyncEvent.table_name.in_(_PURCHASE_TABLES), 1),
        (SyncEvent.table_name.in_(_PRIORITY_TABLES), 2),
        else_=3,
    )
    rows = list(
        db.scalars(
            select(SyncEvent)
            .where(_pending_filter())
            .order_by(priority, SyncEvent.id)
            .limit(limit)
        ).all()
    )
    for ev in rows:
        if ev.status == SyncEventStatus.FAILED.value:
            ev.status = SyncEventStatus.PENDING.value
            ev.last_error = None
    return rows


_SYNC_STATUS_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_SYNC_STATUS_TTL = 15.0


def invalidate_sync_status_cache() -> None:
    """يُستدعى بعد الدفع/السحب حتى لا تبقى الواجهة على «غير متصل» من كاش قديم."""
    _SYNC_STATUS_CACHE["at"] = 0.0
    _SYNC_STATUS_CACHE["payload"] = None


def peek_sync_status_cache() -> dict[str, Any] | None:
    """يعيد حمولة الحالة إن كانت ما تزال ضمن المهلة، بلا استعلام."""
    import time

    cached = _SYNC_STATUS_CACHE.get("payload")
    if cached is None:
        return None
    if (time.monotonic() - float(_SYNC_STATUS_CACHE["at"])) >= _SYNC_STATUS_TTL:
        return None
    return cached


def get_sync_status(db: ORMSession) -> dict[str, Any]:
    import time

    now = time.monotonic()
    cached = peek_sync_status_cache()
    if cached is not None:
        return cached

    settings = get_settings()
    site_id = get_site_id()
    state = get_or_create_sync_state(db, site_id)
    pending_count = count_pending_events(db)
    configured = bool(
        (settings.online_sync_url or "").strip() and (settings.online_sync_api_key or "").strip()
    )
    payload = {
        "enabled": settings.sync_enabled,
        "configured": configured,
        "configured_label_ar": configured_label_ar(
            enabled=settings.sync_enabled, configured=configured
        ),
        "site_id": site_id,
        "online": bool(state.is_online) if configured else True,
        "local_ok": True,
        "pending_count": pending_count,
        "last_push_at": state.last_push_at.isoformat() if state.last_push_at else None,
        "last_pull_at": state.last_pull_at.isoformat() if state.last_pull_at else None,
        "last_error": state.last_error,
        "mode": "offline_first",
        "message_ar": _status_message_ar(
            enabled=settings.sync_enabled,
            configured=configured,
            online=bool(state.is_online) if configured else True,
            pending=pending_count,
        ),
    }
    _SYNC_STATUS_CACHE["at"] = now
    _SYNC_STATUS_CACHE["payload"] = payload
    return payload


def configured_label_ar(*, enabled: bool, configured: bool) -> str:
    """نص عمود «إعداد السيرفر المركزي» — لا نُظهر «غير مكتمل» عندما المزامنة مطفأة عمداً."""
    if not enabled:
        return "غير مطلوب — العمل أوفلاين محلياً"
    if configured:
        return "جاهز"
    return "غير مكتمل (ONLINE_SYNC_URL / API_KEY)"


def _status_message_ar(*, enabled: bool, configured: bool, online: bool, pending: int) -> str:
    if not enabled:
        return "يعمل محلياً بالكامل بدون إنترنت (المزامنة السحابية مطفأة)"
    if not configured:
        return "يعمل أوفلاين — فعّل ONLINE_SYNC_URL لمزامنة السحابة عند عودة الإنترنت"
    if not online:
        return f"أوفلاين — العمل مستمر محلياً · بانتظار المزامنة ({pending})"
    if pending:
        return f"متصل — جارٍ دفع {pending} حدث معلّق"
    return "متصل — المزامنة محدّثة"


def mark_events_sent(
    db: ORMSession,
    event_ids: list[str],
    *,
    acked: bool = False,
    error: str | None = None,
    park: bool = False,
) -> None:
    for event_id in event_ids:
        ev = db.scalar(select(SyncEvent).where(SyncEvent.event_id == event_id))
        if ev is None:
            continue
        ev.sent_at = now_utc()
        if error:
            ev.status = SyncEventStatus.FAILED.value
            ev.retries = MAX_SYNC_RETRIES if park else ev.retries + 1
            ev.last_error = error
        else:
            ev.status = SyncEventStatus.ACKED.value if acked else SyncEventStatus.SENT.value
            ev.acked_at = now_utc() if acked else ev.acked_at


def update_sync_state(
    db: ORMSession,
    *,
    is_online: bool | None = None,
    last_push_at: datetime | None = None,
    last_pull_at: datetime | None = None,
    last_error: str | None = None,
) -> None:
    # احفظ تأكيد الأحداث قبل expire وإلا يُمسح ويُعاد إرسال نفس الصف إلى الأبد.
    db.flush()
    # تجنب خطأ MariaDB 1020 عند تسابق المجدول مع «مزامنة الآن»
    try:
        db.expire_all()
    except Exception:
        pass
    state = get_or_create_sync_state(db, get_site_id())
    try:
        db.refresh(state)
    except Exception:
        pass
    if is_online is not None:
        state.is_online = is_online
    if last_push_at is not None:
        state.last_push_at = last_push_at
    if last_pull_at is not None:
        state.last_pull_at = last_pull_at
    if last_error is not None:
        state.last_error = last_error
    invalidate_sync_status_cache()

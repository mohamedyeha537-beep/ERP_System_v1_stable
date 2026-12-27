"""إلغاء/مسح أصناف أو فاتورة بعد الإرسال للمطبخ — بتفويض مشرف."""
from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

_log = logging.getLogger(__name__)

from modules.authz.models import User
from modules.authz.permissions import SALES_VOID_SUPERVISOR
from modules.authz.service import user_has_permission
from modules.hr.models import Employee, EmployeeStatus
from modules.hr.pos_pin import verify_pos_pin
from modules.inventory.service import apply_movement, get_product_sales_warehouse_id
from modules.inventory.models import StockMovementType
from modules.sales.models import Sale, SaleLine, SaleStatus
from modules.sales.service import (
    SalesError,
    _aggregate_component_needs_for_delta,
    _recalc_sale_total,
    line_kitchen_sent_qty,
    load_sale_with_lines,
)


class VoidError(SalesError):
    pass


def _employee_is_void_supervisor(db: Session, emp: Employee) -> bool:
    if emp.is_pos_supervisor:
        return True
    if emp.user_id is None:
        return False
    user = db.get(User, emp.user_id)
    return user is not None and user_has_permission(user, SALES_VOID_SUPERVISOR)


def void_supervisor_configured(db: Session) -> bool:
    """هل يوجد مشرف يمكنه اعتماد الإلغاء (PIN + صلاحية)؟"""
    for emp in db.scalars(
        select(Employee).where(
            Employee.status == EmployeeStatus.ACTIVE,
            Employee.pos_pin_hash.isnot(None),
            or_(
                Employee.business_domain == "restaurant",
                Employee.business_domain.is_(None),
                Employee.business_domain == "",
            ),
        )
    ).all():
        if _employee_is_void_supervisor(db, emp):
            return True
    return False


def _normalize_phone_digits(phone: str) -> str:
    return "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]


def find_void_supervisor_for_phone(db: Session, phone: str) -> Employee | None:
    """يُطابق مشرف الإلغاء برقم واتساب المشرف أو هاتف الموظف."""
    from modules.settings.service import get_setting

    target = _normalize_phone_digits(phone)
    if not target:
        return None
    admin = _normalize_phone_digits(get_setting(db, "messaging_admin_phone") or "")
    matches: list[Employee] = []
    for emp in db.scalars(
        select(Employee).where(Employee.status == EmployeeStatus.ACTIVE)
    ).all():
        if not _employee_is_void_supervisor(db, emp):
            continue
        emp_phone = _normalize_phone_digits(emp.phone or "")
        if emp_phone and emp_phone == target:
            matches.append(emp)
    if len(matches) == 1:
        return matches[0]
    if admin and target == admin:
        for emp in db.scalars(
            select(Employee).where(Employee.status == EmployeeStatus.ACTIVE)
        ).all():
            if _employee_is_void_supervisor(db, emp):
                return emp
    return None


def void_pin_failure_can_request_supervisor(msg: str) -> bool:
    return "غير صحيح" in msg or "يجب أن يكون 4" in msg


def authenticate_void_supervisor(db: Session, pin: str) -> Employee:
    pin = (pin or "").strip()
    if len(pin) != 4 or not pin.isdigit():
        raise VoidError("كود المشرف يجب أن يكون 4 أرقام.")
    if not void_supervisor_configured(db):
        raise VoidError(
            "لم يُضبط مشرف للإلغاء بعد. فعّل «مشرف نقطة بيع» للموظف وحدّد PIN، "
            "أو امنح صلاحية اعتماد الإلغاء لحساب مرتبط."
        )
    matches: list[Employee] = []
    # مشرفو المطعم فقط (أو بدون نطاق قديم) — لا يُقبل PIN مشرف فندق على إلغاء POS
    for emp in db.scalars(
        select(Employee).where(
            Employee.status == EmployeeStatus.ACTIVE,
            Employee.pos_pin_hash.isnot(None),
            or_(
                Employee.business_domain == "restaurant",
                Employee.business_domain.is_(None),
                Employee.business_domain == "",
            ),
        )
    ).all():
        if not verify_pos_pin(pin, emp.pos_pin_hash):
            continue
        if _employee_is_void_supervisor(db, emp):
            matches.append(emp)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise VoidError("كود المشرف مكرر لأكثر من موظف — راجع المدير.")
    raise VoidError("كود المشرف غير صحيح.")


def _first_otp_void_supervisor(db: Session) -> Employee | None:
    """مشرف واتساب للمطعم (لاعتماد سجلّ OTP) أو أي مشرف إلغاء محلي."""
    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import list_refund_supervisors

    supers = list_refund_supervisors(db, BusinessDomain.RESTAURANT)
    if supers:
        return supers[0]
    for emp in db.scalars(
        select(Employee).where(
            Employee.status == EmployeeStatus.ACTIVE,
            or_(
                Employee.business_domain == "restaurant",
                Employee.business_domain.is_(None),
                Employee.business_domain == "",
            ),
        )
    ).all():
        if _employee_is_void_supervisor(db, emp):
            return emp
    return None


def void_otp_channel_ready(db: Session) -> bool:
    """هل يمكن للكاشير الاعتماد عبر واتساب OTP؟"""
    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_VOID,
        list_refund_supervisors,
        otp_purpose_required,
    )

    if not otp_purpose_required(db, PURPOSE_POS_VOID):
        return False
    return bool(list_refund_supervisors(db, BusinessDomain.RESTAURANT))


def void_auth_ready(db: Session) -> bool:
    """زر الإلغاء يظهر إن وُجد PIN مشرف أو قناة واتساب OTP."""
    return void_supervisor_configured(db) or void_otp_channel_ready(db)


def authorize_void_approver(
    db: Session,
    *,
    sale_id: int,
    supervisor_pin: str = "",
    void_otp: str = "",
) -> Employee:
    """اعتماد إلغاء بعد المطبخ: إما كود مشرف حاضر، أو رمز واتساب يبلّغه المشرف للكاشير.

    - PIN فقط → المشرف ينفّذ بنفسه على الجهاز.
    - OTP فقط → الكاشير يطلب الرمز ويدخله بعد موافقة المشرف على واتساب.
    """
    pin = (supervisor_pin or "").strip()
    otp = (void_otp or "").strip()

    if pin:
        return authenticate_void_supervisor(db, pin)

    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_VOID,
        SupervisorOtpError,
        otp_purpose_required,
        verify_refund_otp,
    )

    if not otp_purpose_required(db, PURPOSE_POS_VOID):
        raise VoidError(
            "أدخل كود المشرف (4 أرقام). اعتماد واتساب معطّل من الإعدادات."
        )
    if not otp:
        raise VoidError(
            "اطلب رمز واتساب للمشرف (زر الإرسال) أو أدخل كود المشرف إن كان حاضراً."
        )
    try:
        verify_refund_otp(
            db,
            purpose=PURPOSE_POS_VOID,
            domain=BusinessDomain.RESTAURANT,
            ref_type="sale",
            ref_id=int(sale_id),
            code=otp,
        )
    except SupervisorOtpError as exc:
        raise VoidError(str(exc)) from exc

    supervisor = _first_otp_void_supervisor(db)
    if supervisor is None:
        raise VoidError(
            "تم قبول الرمز لكن لا يوجد مشرف مسجّل في السجل — راجع إعداد الموظفين."
        )
    return supervisor


def _restore_inventory_for_void(
    db: Session,
    *,
    sale_id: int,
    items: list[tuple[SaleLine, Decimal]],
    user_id: int | None,
    note: str,
) -> None:
    from modules.sales.models import Sale

    sale = db.get(Sale, sale_id)
    if sale is None:
        return
    needs = _aggregate_component_needs_for_delta(db, sale, items)
    if not needs:
        return
    psid = sale.pos_shift_id
    for pid, need in needs.items():
        sales_wh = get_product_sales_warehouse_id(db, pid, pos_shift_id=psid)
        apply_movement(
            db,
            product_id=pid,
            quantity_delta=need,
            movement_type=StockMovementType.SALE_RETURN,
            user_id=user_id,
            sale_id=sale_id,
            warehouse_id=sales_wh,
            note=note[:500],
        )


def void_sent_line_qty(
    db: Session,
    *,
    sale_id: int,
    line_id: int,
    void_qty: Decimal,
    reason: str,
    supervisor: Employee,
    user_id: int | None,
) -> Sale:
    """إلغاء كمية من صنف مُرسَل للمطبخ (جزئي أو كامل) — يتطلب مشرفاً على مستوى المسار."""
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise VoidError("اذكر سبب المسح (3 أحرف على الأقل).")

    try:
        qty = Decimal(str(void_qty)).quantize(Decimal("0.0001"))
    except Exception as exc:  # noqa: BLE001
        raise VoidError("كمية الإلغاء غير صالحة.") from exc
    if qty <= 0:
        raise VoidError("كمية الإلغاء يجب أن تكون أكبر من صفر.")

    sale = load_sale_with_lines(db, sale_id)
    if sale is None or sale.status != SaleStatus.DRAFT:
        raise VoidError("الفاتورة غير موجودة أو ليست قابلة للتعديل.")
    if sale.sent_to_kitchen_at is None:
        raise VoidError("هذا الصنف لم يُرسَل للمطبخ — استخدم الحذف العادي.")

    line = db.get(SaleLine, line_id)
    if line is None or line.sale_id != sale_id:
        raise VoidError("البند غير موجود.")
    sent = line_kitchen_sent_qty(line)
    # فواتير قديمة: الإرسال مسجّل على الفاتورة دون تعبئة kitchen_sent_qty
    if sent <= 0 and sale.sent_to_kitchen_at is not None:
        sent = Decimal(str(line.quantity or 0)).quantize(Decimal("0.0001"))
        line.kitchen_sent_qty = sent
    if sent <= 0:
        raise VoidError("هذا الصنف لم يُرسَل للمطبخ بعد.")
    if qty > sent:
        raise VoidError(f"لا يمكن إلغاء أكثر من الكمية المُرسلة للمطبخ ({sent}).")
    if qty > line.quantity:
        raise VoidError("كمية الإلغاء أكبر من كمية البند.")

    sup_label = (supervisor.full_name_ar or "").strip() or f"#{supervisor.id}"
    note = f"إلغاء صنف — {sup_label}: {reason}"
    pname = ""
    product = getattr(line, "product", None)
    if product is not None:
        pname = (getattr(product, "name_ar", None) or "").strip()
    if not pname:
        pname = f"#{line.product_id}"
    unit_price_snap = line.unit_price

    _restore_inventory_for_void(
        db,
        sale_id=sale_id,
        items=[(line, qty)],
        user_id=user_id,
        note=note,
    )

    from modules.kds.service import create_void_kitchen_tickets

    create_void_kitchen_tickets(db, sale, [(line, qty)], reason)

    new_qty = (line.quantity - qty).quantize(Decimal("0.0001"))
    new_sent = (sent - qty).quantize(Decimal("0.0001"))
    if new_qty <= 0:
        db.delete(line)
        db.flush()
        # أعد تحميل العلاقة بعد الحذف
        sale = load_sale_with_lines(db, sale_id) or sale
    else:
        line.quantity = new_qty
        line.kitchen_sent_qty = new_sent
        from modules.catalog.models import Product
        from modules.catalog.staff_consumption import charged_line_total

        product = getattr(line, "product", None)
        if product is None and line.product_id:
            product = db.get(Product, int(line.product_id))
        line.line_total = charged_line_total(product, new_qty, line.unit_price)
        db.flush()

    _recalc_sale_total(db, sale)

    if not sale.lines:
        _finalize_voided_sale(db, sale, reason=reason)
    db.flush()
    try:
        from modules.sales.service import _log_pos_cart_event

        _log_pos_cart_event(
            db,
            sale,
            action="void",
            summary_ar=f"إلغاء صنف بعد المطبخ: «{pname}» × {qty} — {reason}",
            entity_type="sale_line",
            entity_id=int(line_id),
            before={
                "product": pname,
                "qty": str(qty),
                "unit_price": str(unit_price_snap),
                "supervisor": sup_label,
                "partial": str(new_qty > 0).lower() if new_qty is not None else "false",
            },
            user_id=user_id,
        )
    except Exception:  # noqa: BLE001
        _log.exception(
            "audit log failed for partial void sale_id=%s line_id=%s",
            sale_id,
            line_id,
        )
    return sale


def void_sent_line(
    db: Session,
    *,
    sale_id: int,
    line_id: int,
    reason: str,
    supervisor: Employee,
    user_id: int | None,
    void_qty: Decimal | None = None,
) -> Sale:
    """إلغاء صنف مُرسَل: كمية جزئية عبر void_qty، أو حذف البند بالكامل إن لم تُحدد."""
    if void_qty is not None:
        return void_sent_line_qty(
            db,
            sale_id=sale_id,
            line_id=line_id,
            void_qty=void_qty,
            reason=reason,
            supervisor=supervisor,
            user_id=user_id,
        )

    reason = (reason or "").strip()
    if len(reason) < 3:
        raise VoidError("اذكر سبب المسح (3 أحرف على الأقل).")

    sale = load_sale_with_lines(db, sale_id)
    if sale is None or sale.status != SaleStatus.DRAFT:
        raise VoidError("الفاتورة غير موجودة أو ليست قابلة للتعديل.")
    if sale.sent_to_kitchen_at is None:
        raise VoidError("هذا الصنف لم يُرسَل للمطبخ — استخدم الحذف العادي.")

    line = db.get(SaleLine, line_id)
    if line is None or line.sale_id != sale_id:
        raise VoidError("البند غير موجود.")
    sent = line_kitchen_sent_qty(line)
    if sent <= 0:
        raise VoidError("هذا الصنف لم يُرسَل للمطبخ بعد.")

    # حذف كامل للبند: يُعاد مخزون المُرسل فقط (غير المُرسل لم يُخصم أصلاً).
    return void_sent_line_qty(
        db,
        sale_id=sale_id,
        line_id=line_id,
        void_qty=line.quantity if line.quantity <= sent else sent,
        reason=reason,
        supervisor=supervisor,
        user_id=user_id,
    ) if line.quantity <= sent else _void_sent_line_remove_entire(
        db,
        sale=sale,
        line=line,
        sent=sent,
        reason=reason,
        supervisor=supervisor,
        user_id=user_id,
    )


def _void_sent_line_remove_entire(
    db: Session,
    *,
    sale: Sale,
    line: SaleLine,
    sent: Decimal,
    reason: str,
    supervisor: Employee,
    user_id: int | None,
) -> Sale:
    """يحذف البند كله بعد إبلاغ المطبخ بالمُرسل فقط."""
    sale_id = int(sale.id)
    line_id = int(line.id)
    sup_label = (supervisor.full_name_ar or "").strip() or f"#{supervisor.id}"
    note = f"إلغاء صنف — {sup_label}: {reason}"
    pname = ""
    if line.product is not None:
        pname = (line.product.name_ar or "").strip()
    if not pname:
        pname = f"#{line.product_id}"
    unit_price_snap = line.unit_price
    void_qty = line.quantity

    _restore_inventory_for_void(
        db,
        sale_id=sale_id,
        items=[(line, sent)],
        user_id=user_id,
        note=note,
    )
    from modules.kds.service import create_void_kitchen_tickets

    create_void_kitchen_tickets(db, sale, [(line, sent)], reason)
    db.delete(line)
    db.flush()
    sale = load_sale_with_lines(db, sale_id) or sale
    _recalc_sale_total(db, sale)
    if not sale.lines:
        _finalize_voided_sale(db, sale, reason=reason)
    db.flush()
    try:
        from modules.sales.service import _log_pos_cart_event

        _log_pos_cart_event(
            db,
            sale,
            action="void",
            summary_ar=f"إلغاء صنف بعد المطبخ: «{pname}» × {void_qty} — {reason}",
            entity_type="sale_line",
            entity_id=line_id,
            before={
                "product": pname,
                "qty": str(void_qty),
                "unit_price": str(unit_price_snap),
                "supervisor": sup_label,
            },
            user_id=user_id,
        )
    except Exception:  # noqa: BLE001
        _log.exception(
            "audit log failed for full-line void sale_id=%s line_id=%s",
            sale_id,
            line_id,
        )
    return sale


def void_sent_sale(
    db: Session,
    *,
    sale_id: int,
    reason: str,
    supervisor: Employee,
    user_id: int | None,
) -> Sale:
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise VoidError("اذكر سبب الإلغاء (3 أحرف على الأقل).")

    sale = load_sale_with_lines(db, sale_id)
    if sale is None or sale.status != SaleStatus.DRAFT:
        raise VoidError("الفاتورة غير موجودة أو ليست قابلة للإلغاء.")
    if sale.sent_to_kitchen_at is None:
        raise VoidError("الطلب لم يُرسَل للمطبخ — استخدم إلغاء الطلب العادي.")
    if not sale.lines:
        raise VoidError("الفاتورة فارغة.")

    sup_label = (supervisor.full_name_ar or "").strip() or f"#{supervisor.id}"
    note = f"إلغاء فاتورة — {sup_label}: {reason}"
    void_items: list[tuple[SaleLine, Decimal]] = []
    for ln in list(sale.lines):
        sent = line_kitchen_sent_qty(ln)
        if sent > 0:
            void_items.append((ln, sent))

    if void_items:
        _restore_inventory_for_void(
            db,
            sale_id=sale_id,
            items=void_items,
            user_id=user_id,
            note=note,
        )
        from modules.kds.service import cancel_sale_kitchen_tickets, create_void_kitchen_tickets

        create_void_kitchen_tickets(db, sale, void_items, reason)
        cancel_sale_kitchen_tickets(db, sale_id)

    _finalize_voided_sale(db, sale, reason=reason)
    db.flush()
    try:
        from modules.sales.service import _log_pos_cart_event

        _log_pos_cart_event(
            db,
            sale,
            action="void",
            summary_ar=f"إلغاء فاتورة بعد المطبخ #{sale.id} — {reason}",
            entity_type="sale",
            entity_id=int(sale.id),
            before={"supervisor": sup_label, "lines": len(void_items)},
            user_id=user_id,
        )
    except Exception:  # noqa: BLE001
        pass
    return sale


def cancel_kds_rejected_sale(
    db: Session,
    *,
    sale_id: int,
    reason: str,
    user_id: int | None,
) -> Sale:
    """إلغاء طلب مرسل للمطبخ بعد رفضه من KDS، بدون PIN لأن الرفض مصدره المطبخ."""
    reason = (reason or "").strip() or "رفض من شاشة المطبخ"
    sale = load_sale_with_lines(db, sale_id)
    if sale is None or sale.status != SaleStatus.DRAFT:
        raise VoidError("الطلب غير موجود أو لم يعد قابلاً للإلغاء.")
    if sale.sent_to_kitchen_at is None:
        raise VoidError("الطلب لم يُرسل للمطبخ.")

    void_items: list[tuple[SaleLine, Decimal]] = []
    for ln in list(sale.lines):
        sent = line_kitchen_sent_qty(ln)
        if sent > 0:
            void_items.append((ln, sent))

    if void_items:
        _restore_inventory_for_void(
            db,
            sale_id=sale_id,
            items=void_items,
            user_id=user_id,
            note=f"إلغاء رفض المطبخ: {reason}"[:500],
        )

    from modules.kds.service import cancel_sale_kitchen_tickets

    cancel_sale_kitchen_tickets(db, sale_id)
    _finalize_voided_sale(db, sale, reason=reason)
    db.flush()
    return sale


def _finalize_voided_sale(db: Session, sale: Sale, *, reason: str = "") -> None:
    sale.status = SaleStatus.CANCELLED
    try:
        from modules.notifications.marketing_hooks import emit_order_cancelled

        emit_order_cancelled(db, sale, reason=reason or "إلغاء بعد المطبخ")
    except Exception:  # noqa: BLE001
        pass

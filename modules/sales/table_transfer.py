"""نقل طلبات الطاولة: طاولة كاملة أو أصناف محددة — مع حماية من فقدان الفاتورة."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from modules.catalog.models import DiningTable
from modules.hr.models import Employee
from modules.sales.models import Sale, SaleContext, SaleLine, SaleSource, SaleStatus
from modules.sales.service import (
    _recalc_sale_total,
    create_draft_sale,
    find_draft_for_table,
    is_meaningful_open_order,
    load_sale_with_lines,
)


class TableTransferError(ValueError):
    pass


def _lock_sale(db: Session, sale_id: int) -> Sale:
    sale = db.execute(
        select(Sale)
        .where(Sale.id == int(sale_id))
        .options(selectinload(Sale.lines))
        .with_for_update()
    ).scalar_one_or_none()
    if sale is None:
        raise TableTransferError("الفاتورة غير موجودة.")
    return sale


def _require_open_table_draft(sale: Sale, *, label: str) -> None:
    if sale.status != SaleStatus.DRAFT:
        raise TableTransferError(f"{label}: الفاتورة ليست مسودة مفتوحة.")
    if sale.source != SaleSource.POS:
        raise TableTransferError(f"{label}: النقل متاح لطلبات نقطة البيع فقط.")
    if sale.context_type != SaleContext.TABLE:
        raise TableTransferError(f"{label}: النقل متاح لطلبات الطاولة فقط.")
    if not sale.table_id:
        raise TableTransferError(f"{label}: الطلب غير مربوط بطاولة.")


def _require_active_table(db: Session, table_id: int) -> DiningTable:
    table = db.get(DiningTable, int(table_id))
    if table is None or not table.is_active:
        raise TableTransferError("الطاولة الهدف غير موجودة أو غير نشطة.")
    return table


def authorize_table_transfer(
    db: Session,
    *,
    sale_id: int,
    supervisor_pin: str = "",
    transfer_otp: str = "",
) -> Employee:
    """اعتماد نقل الأصناف: PIN مشرف أو OTP واتساب."""
    pin = (supervisor_pin or "").strip()
    otp = (transfer_otp or "").strip()
    if pin:
        from modules.sales.void_service import VoidError, authenticate_void_supervisor

        try:
            return authenticate_void_supervisor(db, pin)
        except VoidError as exc:
            raise TableTransferError(str(exc)) from exc

    from modules.platform.business_domain import BusinessDomain
    from modules.security.supervisor_otp import (
        PURPOSE_POS_TABLE_TRANSFER,
        SupervisorOtpError,
        otp_purpose_required,
        verify_refund_otp,
    )
    from modules.sales.void_service import _first_otp_void_supervisor

    if not otp_purpose_required(db, PURPOSE_POS_TABLE_TRANSFER):
        raise TableTransferError(
            "أدخل كود المشرف (4 أرقام). اعتماد واتساب لنقل الطاولة معطّل من الإعدادات."
        )
    if not otp:
        raise TableTransferError(
            "نقل الأصناف يتطلب كود المشرف أو رمز واتساب — اطلب الرمز أو أدخل الكود."
        )
    try:
        verify_refund_otp(
            db,
            purpose=PURPOSE_POS_TABLE_TRANSFER,
            domain=BusinessDomain.RESTAURANT,
            ref_type="sale",
            ref_id=int(sale_id),
            code=otp,
        )
    except SupervisorOtpError as exc:
        raise TableTransferError(str(exc)) from exc
    supervisor = _first_otp_void_supervisor(db)
    if supervisor is None:
        raise TableTransferError(
            "تم قبول الرمز لكن لا يوجد مشرف مسجّل — راجع إعداد الموظفين."
        )
    return supervisor


def transfer_whole_table(
    db: Session,
    *,
    source_sale_id: int,
    target_table_id: int,
    user_id: int,
    pos_shift_id: int | None = None,
) -> Sale:
    """نقل الطلب بالكامل إلى طاولة أخرى مع الإبقاء على نفس الفاتورة والأصناف والإجمالي.

    يرفض النقل إن كانت الطاولة الهدف مشغولة بطلب ذي بنود (لمنع دمج/فقدان غير مقصود).
    """
    target = _require_active_table(db, target_table_id)
    source = _lock_sale(db, source_sale_id)
    _require_open_table_draft(source, label="المصدر")
    if not source.lines:
        raise TableTransferError("لا توجد أصناف لنقلها من هذه الطاولة.")
    if int(source.table_id) == int(target.id):
        raise TableTransferError("الطلب على الطاولة الهدف بالفعل.")

    existing = find_draft_for_table(
        db,
        user_id=user_id,
        table_id=int(target.id),
        pos_shift_id=pos_shift_id,
    )
    if existing is not None and existing.id != source.id and is_meaningful_open_order(existing):
        raise TableTransferError(
            f"الطاولة «{target.name_ar}» مشغولة بطلب آخر — "
            "أفرغها أو انقل الأصناف واحداً واحداً بعد إدخال الكود."
        )
    if existing is not None and existing.id != source.id and not is_meaningful_open_order(existing):
        # مسودة فارغة على الهدف: ألغِها حتى لا تبقى فاتورتان لنفس الطاولة
        existing.status = SaleStatus.CANCELLED
        existing.table_id = None
        db.flush()

    before_total = Decimal(str(source.total or 0)).quantize(Decimal("0.001"))
    line_ids = [int(ln.id) for ln in source.lines]
    source.table_id = int(target.id)
    source.context_type = SaleContext.TABLE
    db.flush()
    _recalc_sale_total(db, source)
    after = load_sale_with_lines(db, source.id)
    if after is None:
        raise TableTransferError("تعذّر التحقق من الفاتورة بعد النقل.")
    after_total = Decimal(str(after.total or 0)).quantize(Decimal("0.001"))
    after_ids = [int(ln.id) for ln in after.lines]
    if after.table_id != int(target.id):
        raise TableTransferError("فشل تثبيت الطاولة الهدف — لم يُحفظ النقل.")
    if after_total != before_total or sorted(after_ids) != sorted(line_ids):
        raise TableTransferError(
            "تم إيقاف النقل: تغيّر الإجمالي أو الأصناف أثناء العملية — لم تُفقد البيانات."
        )
    return after


def _destination_draft(
    db: Session,
    *,
    user_id: int,
    target_table_id: int,
    pos_shift_id: int | None,
    source: Sale,
) -> Sale:
    existing = find_draft_for_table(
        db,
        user_id=user_id,
        table_id=int(target_table_id),
        pos_shift_id=pos_shift_id,
    )
    if existing is not None and existing.id != source.id:
        return _lock_sale(db, existing.id)
    draft = create_draft_sale(
        db,
        user_id=user_id,
        source=SaleSource.POS,
        pos_shift_id=pos_shift_id if pos_shift_id is not None else source.pos_shift_id,
    )
    draft.context_type = SaleContext.TABLE
    draft.table_id = int(target_table_id)
    if source.guest_count:
        draft.guest_count = int(source.guest_count)
    db.flush()
    return _lock_sale(db, draft.id)


def move_lines_to_table(
    db: Session,
    *,
    source_sale_id: int,
    target_table_id: int,
    line_ids: list[int],
    user_id: int,
    supervisor_pin: str = "",
    transfer_otp: str = "",
    pos_shift_id: int | None = None,
    require_auth: bool = True,
) -> Sale:
    """نقل أصناف محددة إلى طاولة أخرى بعد كود المشرف.

    لا يُسمح بنقل أصناف أُرسلت للمطبخ جزئياً (لتفادي انفصال التذكرة عن الفاتورة).
    يتحقق من بقاء مجموع قيم البنود المنقولة بعد النقل.
    """
    ids = sorted({int(x) for x in line_ids if int(x) > 0})
    if not ids:
        raise TableTransferError("اختر صنفاً واحداً على الأقل للنقل.")

    if require_auth:
        authorize_table_transfer(
            db,
            sale_id=source_sale_id,
            supervisor_pin=supervisor_pin,
            transfer_otp=transfer_otp,
        )

    target = _require_active_table(db, target_table_id)
    source = _lock_sale(db, source_sale_id)
    _require_open_table_draft(source, label="المصدر")
    if int(source.table_id) == int(target.id):
        raise TableTransferError("الطاولة الهدف هي نفسها المصدر.")

    by_id = {int(ln.id): ln for ln in source.lines}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise TableTransferError("أحد الأصناف المحددة لم يعد على فاتورة المصدر.")

    selected = [by_id[i] for i in ids]
    for ln in selected:
        sent = Decimal(str(getattr(ln, "kitchen_sent_qty", 0) or 0))
        if sent > 0:
            raise TableTransferError(
                "لا يمكن نقل أصناف أُرسلت للمطبخ بشكل جزئي — "
                "انقل الطاولة بالكامل للحفاظ على الربط مع المطبخ والفاتورة."
            )

    moved_value = sum(
        (Decimal(str(ln.line_total or 0)) for ln in selected), Decimal("0")
    ).quantize(Decimal("0.001"))

    dest = _destination_draft(
        db,
        user_id=user_id,
        target_table_id=int(target.id),
        pos_shift_id=pos_shift_id,
        source=source,
    )
    _require_open_table_draft(dest, label="الهدف")

    for ln in selected:
        ln.sale_id = int(dest.id)
    db.flush()

    _recalc_sale_total(db, source)
    _recalc_sale_total(db, dest)

    source_after = load_sale_with_lines(db, source.id)
    dest_after = load_sale_with_lines(db, dest.id)
    if source_after is None or dest_after is None:
        raise TableTransferError("تعذّر التحقق بعد النقل.")

    dest_ids = {int(ln.id) for ln in dest_after.lines}
    if not set(ids).issubset(dest_ids):
        raise TableTransferError(
            "تم إيقاف النقل: لم تصل كل الأصناف للطاولة الهدف — راجع الفاتورتين."
        )
    if any(int(ln.id) in ids for ln in source_after.lines):
        raise TableTransferError(
            "تم إيقاف النقل: بقيت أصناف على المصدر بعد النقل — لم تكتمل العملية."
        )

    dest_moved_value = sum(
        (
            Decimal(str(ln.line_total or 0))
            for ln in dest_after.lines
            if int(ln.id) in set(ids)
        ),
        Decimal("0"),
    ).quantize(Decimal("0.001"))
    if dest_moved_value != moved_value:
        raise TableTransferError(
            "تم إيقاف النقل: تغيّرت قيمة الأصناف المنقولة — لم تُفقد البيانات من المصدر."
        )

    # إن فرغ المصدر من البنود ولم يُرسل للمطبخ، ألغِ المسودة الفارغة حتى لا تعلق طاولة وهمية
    if not source_after.lines and source_after.sent_to_kitchen_at is None:
        source_after.status = SaleStatus.CANCELLED
        source_after.table_id = None
        source_after.total = Decimal("0")
        db.flush()

    return dest_after

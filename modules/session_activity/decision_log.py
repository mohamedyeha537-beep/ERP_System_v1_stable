"""نص وأحداث سجل القرار لجلسات الفندق وعفو العجز.

يُكتب في لوج الخادم وفي سجل نشاط الجلسات حتى تُراجع الصفحة
ويظهر سبب الرفض أو الفرق دون تخمين.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy.orm import Session

log = logging.getLogger("pos.decisions")


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.001"))


def _gap_phrase(label: str, cashier, moved) -> str:
    diff = (_q(moved) - _q(cashier)).quantize(Decimal("0.001"))
    if abs(diff) <= Decimal("0.0005"):
        return ""
    if diff < 0:
        return f"عجز {label} {abs(diff)}"
    return f"زيادة {label} {diff}"


def close_count_summary(
    *,
    shift_id: int,
    expected_cash,
    expected_bank,
    counted_cash,
    counted_bank,
    accept_counted: bool,
) -> str:
    """سبب فرق الإقفال: المعدود مقابل إيصالات الجلسة."""
    exp_c, exp_b = _q(expected_cash), _q(expected_bank)
    cnt_c, cnt_b = _q(counted_cash), _q(counted_bank)
    head = (
        f"إقفال جلسة فندق #{int(shift_id)}: "
        f"المتوقع من الإيصالات كاش {exp_c} مصرف {exp_b}، "
        f"المعدود كاش {cnt_c} مصرف {cnt_b}."
    )
    if accept_counted:
        return (
            head
            + " اعتُمد المعدود دون تسجيل عجز محاسبي، "
            "لذلك لا يظهر فرق على الموظف."
        )
    parts = [
        p
        for p in (
            _gap_phrase("كاش", exp_c, cnt_c),
            _gap_phrase("مصرف", exp_b, cnt_b),
        )
        if p
    ]
    if not parts:
        return head + " المعدود يطابق إيصالات الجلسة."
    return (
        head
        + " "
        + " و".join(parts)
        + " لأن المعدود يختلف عن إيصالات الجلسة. "
        "الفرق للمراجعة ولا يُخصم من الراتب تلقائياً."
    )


def handoff_result_summary(
    *,
    shift_id: int,
    cashier_cash,
    cashier_bank,
    asked_cash,
    asked_bank,
    transferred_cash,
    transferred_bank,
    wallet_cash,
    wallet_bank,
    note: str = "",
) -> str:
    """سبب ما حُوّل فعلياً مقابل ما سجّله الكاشير وما في المحفظة."""
    c_cash, c_bank = _q(cashier_cash), _q(cashier_bank)
    a_cash, a_bank = _q(asked_cash), _q(asked_bank)
    t_cash, t_bank = _q(transferred_cash), _q(transferred_bank)
    w_cash, w_bank = _q(wallet_cash), _q(wallet_bank)
    head = (
        f"اعتماد جلسة فندق #{int(shift_id)}: "
        f"الكاشير كاش {c_cash} مصرف {c_bank}. "
        f"طُلب تحويل كاش {a_cash} مصرف {a_bank}. "
        f"رصيد محفظة الاستقبال كاش {w_cash} مصرف {w_bank}. "
        f"حُوّل كاش {t_cash} مصرف {t_bank}."
    )
    bits: list[str] = []
    swapped_bank_to_cash = (
        a_bank > Decimal("0.0005")
        and t_bank <= Decimal("0.0005")
        and t_cash >= a_bank
        and a_cash <= Decimal("0.0005")
    )
    swapped_cash_to_bank = (
        a_cash > Decimal("0.0005")
        and t_cash <= Decimal("0.0005")
        and t_bank >= a_cash
        and a_bank <= Decimal("0.0005")
    )
    if swapped_bank_to_cash:
        bits.append(
            f"مصرف الكاشير {a_bank} حُوّل من محفظة الكاش لأن رصيد المصرف لا يغطيه والكاش يغطي المبلغ كاملاً."
        )
    elif swapped_cash_to_bank:
        bits.append(
            f"كاش الكاشير {a_cash} حُوّل من محفظة المصرف لأن رصيد الكاش لا يغطيه والمصرف يغطي المبلغ كاملاً."
        )
    gaps = [
        p
        for p in (
            _gap_phrase("كاش", c_cash, t_cash),
            _gap_phrase("مصرف", c_bank, t_bank),
        )
        if p
    ]
    if gaps and not (swapped_bank_to_cash or swapped_cash_to_bank):
        bits.append(
            " و".join(gaps)
            + " لأن المطلوب أكبر من رصيد المحفظة. "
            "المبلغ الناقص لم يُنقل ولم يُخصم من الراتب."
        )
    extra = (note or "").strip()
    if extra:
        bits.append(extra)
    if not bits:
        bits.append("المحوَّل يطابق تسليم الكاشير ورصيد المحفظة يكفي.")
    return head + " " + " ".join(bits)


def forgive_failure_summary(
    *,
    shift_id: int,
    amount,
    kind_ar: str,
    wallet_name: str,
    wallet_balance,
    error: str,
) -> str:
    """سبب بقاء بطاقة العجز: العفو رُفض قبل أن يُصفَّر السجل."""
    text = (
        f"رُفض عفو عجز {kind_ar} جلسة #{int(shift_id)} "
        f"بمبلغ {_q(amount)} من «{wallet_name}» "
        f"(رصيدها {_q(wallet_balance)}). السبب: {(error or '').strip()} "
        "السجل بقي لأن المصروف لم يُسجَّل."
    )
    if "المالك" in (error or ""):
        text += (
            " حساب المالك لا يظهر في قائمة العفو لأنه مستبعد من محافظ الصرف. "
            "اختر خزينة من نفس نوع العجز وفيها رصيد كافٍ."
        )
    return text


def record_decision(
    db: Session,
    *,
    domain: str,
    action: str,
    summary_ar: str,
    shift_id: int | None = None,
    user_id: int | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    meta: dict | None = None,
    commit: bool = False,
) -> None:
    """يكتب السبب في لوج الخادم وفي سجل النشاط. commit بعد الرفض حتى لا يُمسح مع التراجع."""
    log.info("%s | %s", action, summary_ar)
    try:
        from modules.session_activity.service import log_session_event

        log_session_event(
            db,
            domain=domain,
            action=action,
            summary_ar=summary_ar,
            shift_id=shift_id,
            actor_user_id=user_id,
            entity_type=entity_type,
            entity_id=entity_id,
            meta=meta,
        )
        if commit:
            db.commit()
    except Exception:  # noqa: BLE001
        log.exception("تعذّر حفظ قرار الجلسة في سجل النشاط action=%s", action)
        if commit:
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                log.exception("تعذّر التراجع بعد فشل سجل القرار")

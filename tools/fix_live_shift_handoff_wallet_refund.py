# -*- coding: utf-8 -*-
"""إصلاح مبلغ تسليم الخزينة عندما استرداد المحفظة خصم الرصيد دون تحديث إقفال الجلسة.

الحالة الشائعة: رصيد استقبال كاش = 265، بينما «تسليم كاش» = 1765 (= 265 + 1500).

الاستخدام على السيرفر:
  cd /home/posbaytak/pos_app && source .venv/bin/activate
  python tools/fix_live_shift_handoff_wallet_refund.py          # معاينة
  python tools/fix_live_shift_handoff_wallet_refund.py --apply  # تطبيق
"""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal

from sqlalchemy import select, text

# ORM bootstrap
import pkgutil
import importlib
import modules

for m in pkgutil.walk_packages(modules.__path__, "modules."):
    if m.name.endswith(".models"):
        try:
            importlib.import_module(m.name)
        except Exception:
            pass

from infra.db import get_session_factory
from modules.hotel.shift_models import HotelShift, HotelShiftStatus
from modules.payments.models import Purchase, PurchaseKind, PaymentMethodKind


def money3(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.001"))


def _is_cash(purchase: Purchase) -> bool:
    kind = getattr(getattr(purchase, "method", None), "kind", None)
    return kind == PaymentMethodKind.CASH or (
        kind is not None and str(getattr(kind, "value", kind)).upper() == "CASH"
    )


def _is_wallet_refund(purchase: Purchase) -> bool:
    cat = (purchase.expense_category or "").strip()
    note = (purchase.note or "").strip()
    return cat.startswith("استرداد محفظة") or "استرداد محفظة" in note


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="تطبيق التصحيح")
    args = ap.parse_args()

    db = get_session_factory()()
    try:
        pending = list(
            db.scalars(
                select(HotelShift)
                .where(
                    HotelShift.status == HotelShiftStatus.CLOSED,
                    HotelShift.treasury_handoff_at.is_(None),
                )
                .order_by(HotelShift.id.desc())
            ).all()
        )
        if not pending:
            print("لا توجد جلسات فندق مغلقة بانتظار تسليم الخزينة.")
            return 0

        fixed = 0
        for sh in pending:
            claimed = money3(
                sh.counted_cash if sh.counted_cash is not None else sh.expected_cash
            )
            print(
                f"\nجلسة #{sh.id}: expected={sh.expected_cash} counted={sh.counted_cash} "
                f"claimed={claimed} expenses={sh.total_expenses} "
                f"opened={sh.opened_at} closed={sh.closed_at}"
            )

            q = (
                select(Purchase)
                .where(Purchase.kind == PurchaseKind.EXPENSE)
                .order_by(Purchase.id)
            )
            purchases = list(db.scalars(q).all())
            in_window: list[Purchase] = []
            for p in purchases:
                if not _is_wallet_refund(p):
                    continue
                if p.hotel_shift_id == sh.id:
                    in_window.append(p)
                    continue
                if p.hotel_shift_id is not None:
                    continue
                if sh.opened_at and p.created_at and p.created_at < sh.opened_at:
                    continue
                if sh.closed_at and p.created_at and p.created_at > sh.closed_at:
                    continue
                # بدون hotel_shift_id وداخل نافذة الجلسة
                if sh.opened_at is not None:
                    in_window.append(p)

            if not in_window:
                print("  لا استرداد محفظة مرتبط/مرشّح — تخطي.")
                continue

            refund_cash = money3(0)
            refund_all = money3(0)
            for p in in_window:
                amt = money3(p.amount)
                refund_all += amt
                if _is_cash(p):
                    refund_cash += amt
                print(
                    f"  استرداد #{p.id}: {amt} cat={p.expense_category!r} "
                    f"shift_id={p.hotel_shift_id} cash={_is_cash(p)}"
                )

            # إذا المعدود/المتوقع لم يخصم الاسترداد الكاش
            new_expected = money3(sh.expected_cash) - refund_cash
            new_counted = money3(
                sh.counted_cash if sh.counted_cash is not None else sh.expected_cash
            )
            # إن كان المعدود ≈ المتوقع القديم (لم يُحصَ فعلياً على 265) خصم الاسترداد منه أيضاً
            if abs(new_counted - money3(sh.expected_cash)) < Decimal("0.002"):
                new_counted = new_counted - refund_cash
            elif new_counted > new_expected and abs(new_counted - claimed) < Decimal("0.002"):
                # المعدود يطابق المطالبة الخاطئة
                if abs(claimed - (new_expected + refund_cash)) < Decimal("0.002"):
                    new_counted = new_expected

            # حالة معروفة: 1765 → 265 مع استرداد 1500
            if refund_cash > 0 and claimed == money3(new_expected + refund_cash):
                new_counted = new_expected

            new_expenses = money3(sh.total_expenses) + money3(0)
            already = money3(sh.total_expenses)
            # أضف فقط ما لم يُحتسب إذا كان total_expenses أقل من مجموع الاستردادات المرتبطة
            linked_total = money3(
                sum(
                    (money3(p.amount) for p in in_window if p.hotel_shift_id == sh.id),
                    Decimal("0"),
                )
            )
            orphan_total = refund_all - linked_total
            if already < refund_all - Decimal("0.001"):
                new_expenses = already + orphan_total
                if new_expenses < refund_all:
                    new_expenses = refund_all

            print(
                f"  → تصحيح مقترح: expected {sh.expected_cash}→{new_expected} "
                f"counted {sh.counted_cash}→{new_counted} "
                f"expenses {sh.total_expenses}→{new_expenses}"
            )

            if new_expected < 0 or new_counted < 0:
                print("  تحذير: ناتج سالب — راجع يدوياً، لن يُطبَّق تلقائياً.")
                continue

            if (
                money3(sh.expected_cash) == new_expected
                and money3(sh.counted_cash) == new_counted
                and money3(sh.total_expenses) == new_expenses
                and all(p.hotel_shift_id == sh.id for p in in_window)
            ):
                print("  الجلسة مضبوطة مسبقاً.")
                continue

            if not args.apply:
                print("  (معاينة فقط — أعد التشغيل مع --apply)")
                continue

            for p in in_window:
                if p.hotel_shift_id != sh.id:
                    p.hotel_shift_id = sh.id
            sh.expected_cash = new_expected
            sh.counted_cash = new_counted
            sh.cash_difference = money3(new_counted - new_expected)
            sh.total_expenses = new_expenses
            db.commit()
            fixed += 1
            print("  ✓ تم التطبيق.")

        if not args.apply:
            print("\nلم يُغيَّر شيء. للتصحيح: python tools/fix_live_shift_handoff_wallet_refund.py --apply")
        else:
            print(f"\nتم إصلاح {fixed} جلسة/جلسات.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

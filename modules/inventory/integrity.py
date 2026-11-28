"""ضوابط مكافحة التلاعب في المخزون — عتبات وموافقة مشرف."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from modules.sales.void_service import VoidError, authenticate_void_supervisor
from modules.settings.service import get_setting

WASTE_SUPERVISOR_QTY_KEY = "inventory_waste_supervisor_qty"
COUNT_GAIN_SUPERVISOR_QTY_KEY = "inventory_count_gain_supervisor_qty"
DEFAULT_WASTE_QTY = Decimal("5")
DEFAULT_COUNT_GAIN_QTY = Decimal("5")


class InventoryIntegrityError(Exception):
    pass


def _qty_setting(db: Session, key: str, default: Decimal) -> Decimal:
    raw = (get_setting(db, key, str(default)) or str(default)).strip()
    try:
        val = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return default
    return val if val > 0 else default


def waste_requires_supervisor(db: Session, quantity: Decimal) -> bool:
    return Decimal(str(quantity or 0)) >= _qty_setting(
        db, WASTE_SUPERVISOR_QTY_KEY, DEFAULT_WASTE_QTY
    )


def count_gain_requires_supervisor(db: Session, gain_qty: Decimal) -> bool:
    return Decimal(str(gain_qty or 0)) >= _qty_setting(
        db, COUNT_GAIN_SUPERVISOR_QTY_KEY, DEFAULT_COUNT_GAIN_QTY
    )


def require_inventory_supervisor_pin(db: Session, pin: str) -> int | None:
    """يعيد user_id للمشرف إن وُجد، وإلا employee فقط بدون user."""
    try:
        emp = authenticate_void_supervisor(db, pin)
    except VoidError as e:
        raise InventoryIntegrityError(str(e)) from e
    return emp.user_id

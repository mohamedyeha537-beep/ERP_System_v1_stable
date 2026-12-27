"""تعديل فاتورة شراء مدفوعة من عهدة المشتريات — يجب أن يُسمح بالحفظ وتحديث الدفعة."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_purchase_edit_custody_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import Product, ProductCategory, ProductKind  # noqa: E402
from modules.inventory.service import get_main_warehouse  # noqa: E402
from modules.payments.models import PaymentMethodDomain, PurchasePayment  # noqa: E402
from modules.payments.purchase_edit import (  # noqa: E402
    PurchaseEditError,
    edit_inventory_purchase,
)
from modules.payments.service import (  # noqa: E402
    InventoryPurchaseLineIn,
    ensure_purchase_custody_payment_method,
    record_inventory_purchase,
)


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def _stock_product(db) -> Product:
    cat = ProductCategory(name_ar=f"م-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=f"مادة-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="كغ",
        kind=ProductKind.STOCK_ONLY,
        sell_price=Decimal("0"),
        is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def test_edit_inventory_purchase_allows_custody_and_updates_payment(db):
    pm = ensure_purchase_custody_payment_method(
        db, domain=PaymentMethodDomain.RESTAURANT
    )
    wh = get_main_warehouse(db)
    prod = _stock_product(db)

    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد اختبار",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("2"), Decimal("10.000")),
            InventoryPurchaseLineIn(prod.id, Decimal("2"), Decimal("10.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
    )
    db.flush()
    assert Decimal(str(purchase.amount)) == Decimal("40.000")
    payments = list(
        db.scalars(
            select(PurchasePayment).where(PurchasePayment.purchase_id == purchase.id)
        ).all()
    )
    assert len(payments) == 1
    assert Decimal(str(payments[0].amount)) == Decimal("40.000")

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(pm.id),
        supplier="مورد اختبار",
        supplier_phone=None,
        note=None,
        lines=[InventoryPurchaseLineIn(prod.id, Decimal("2"), Decimal("10.000"))],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()

    assert Decimal(str(edited.amount)) == Decimal("20.000")
    payments = list(
        db.scalars(
            select(PurchasePayment).where(PurchasePayment.purchase_id == edited.id)
        ).all()
    )
    assert len(payments) == 1
    assert Decimal(str(payments[0].amount)) == Decimal("20.000")
    assert int(payments[0].payment_method_id) == int(pm.id)
    assert sync.refunded_total == Decimal("20.000")
    assert sync.paid_after == Decimal("20.000")
    assert "أُعيد" in sync.message_ar


def test_edit_reduces_total_on_credit_invoice_no_refund(db):
    """آجل: تخفيض الإجمالي ينقص الدين للمورد فقط — بلا إرجاع نقدي."""
    from modules.payments.service import ensure_supplier_credit_payment_method

    credit = ensure_supplier_credit_payment_method(db)
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(credit.id),
        supplier="مورد آجل",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("13"), Decimal("1000.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
        invoice_image_filename="uploads/test_invoice_credit.jpg",
    )
    db.flush()
    assert Decimal(str(purchase.amount)) == Decimal("13000.000")
    assert (
        db.scalars(
            select(PurchasePayment).where(PurchasePayment.purchase_id == purchase.id)
        ).first()
        is None
    )

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(credit.id),
        supplier="مورد آجل",
        supplier_phone=None,
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("11"), Decimal("1000.000")),
        ],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("11000.000")
    assert sync.refunded_total == Decimal("0")
    assert sync.paid_after == Decimal("0")
    assert "آجل" in sync.message_ar or "بلا دفعات" in sync.message_ar


def test_edit_partial_paid_keeps_payments_when_still_under_new_total(db):
    """مدفوع جزئياً والمدفوع ≤ الإجمالي الجديد: الدفعات تبقى؛ ينقص المتبقي فقط."""
    from modules.payments.shift_handoff_service import ensure_main_treasury_payment_method
    from modules.payments.models import PaymentMethodKind
    from modules.payments.service import (
        ensure_supplier_credit_payment_method,
        record_purchase_payment,
    )

    credit = ensure_supplier_credit_payment_method(db)
    cash = ensure_main_treasury_payment_method(db, PaymentMethodKind.CASH)
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(credit.id),
        supplier="مورد جزئي",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("13"), Decimal("1000.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
        invoice_image_filename="uploads/test_invoice_under.jpg",
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(cash.id),
        amount=Decimal("5000.000"),
        user_id=1,
    )
    db.flush()

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(credit.id),
        supplier="مورد جزئي",
        supplier_phone=None,
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("11"), Decimal("1000.000")),
        ],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("11000.000")
    assert sync.paid_after == Decimal("5000.000")
    assert sync.refunded_total == Decimal("0")
    payments = list(
        db.scalars(
            select(PurchasePayment).where(PurchasePayment.purchase_id == edited.id)
        ).all()
    )
    assert len(payments) == 1
    assert Decimal(str(payments[0].amount)) == Decimal("5000.000")


def test_edit_partial_paid_refunds_excess_to_original_wallet(db):
    """مدفوع جزئياً والمدفوع > الإجمالي الجديد: يُعاد الفرق لنفس محفظة الدفعة."""
    from modules.payments.shift_handoff_service import ensure_main_treasury_payment_method
    from modules.payments.models import PaymentMethodKind
    from modules.payments.service import (
        ensure_supplier_credit_payment_method,
        record_purchase_payment,
    )

    credit = ensure_supplier_credit_payment_method(db)
    cash = ensure_main_treasury_payment_method(db, PaymentMethodKind.CASH)
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(credit.id),
        supplier="مورد زيادة",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("13"), Decimal("1000.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
        invoice_image_filename="uploads/test_invoice_partial.jpg",
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(cash.id),
        amount=Decimal("12000.000"),
        user_id=1,
    )
    db.flush()

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(credit.id),
        supplier="مورد زيادة",
        supplier_phone=None,
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("11"), Decimal("1000.000")),
        ],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("11000.000")
    assert sync.refunded_total == Decimal("1000.000")
    assert sync.paid_after == Decimal("11000.000")
    assert sync.refund_lines
    assert sync.refund_lines[0][1] == Decimal("1000.000")


def test_edit_inventory_purchase_rejects_invalid_wallet(db):
    from modules.payments.models import PaymentMethod, PaymentMethodKind

    bad = PaymentMethod(
        name_ar=f"محفظة-غير-صالحة-{uuid.uuid4().hex[:5]}",
        kind=PaymentMethodKind.CASH,
        is_active=True,
        can_pay=True,
        sort_order=99,
    )
    db.add(bad)
    db.flush()
    pm = ensure_purchase_custody_payment_method(
        db, domain=PaymentMethodDomain.RESTAURANT
    )
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(pm.id),
        supplier="مورد",
        note=None,
        lines=[InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("5.000"))],
        user_id=1,
        warehouse_id=int(wh.id),
    )
    with pytest.raises(PurchaseEditError, match="فواتير الشراء"):
        edit_inventory_purchase(
            db,
            purchase_id=int(purchase.id),
            payment_method_id=int(bad.id),
            supplier="مورد",
            supplier_phone=None,
            note=None,
            lines=[InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("5.000"))],
            warehouse_id=int(wh.id),
            user_id=1,
        )


def test_numbered_custody_wallet_name_is_accepted(db):
    """أسماء مثل «عهدة مشتريات - مطعم - 2» يجب أن تُقبل عند التعديل."""
    from modules.payments.models import PaymentMethod, PaymentMethodKind
    from modules.payments.service import assert_purchase_term_payment_method

    numbered = PaymentMethod(
        name_ar="عهدة مشتريات - مطعم - 2",
        kind=PaymentMethodKind.CASH,
        is_active=True,
        can_pay=True,
        sort_order=50,
    )
    db.add(numbered)
    db.flush()
    pm = assert_purchase_term_payment_method(db, int(numbered.id))
    assert int(pm.id) == int(numbered.id)

    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(numbered.id),
        supplier="مورد عهدة مرقمة",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("2"), Decimal("10.000")),
            InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("10.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
    )
    db.flush()
    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(numbered.id),
        supplier="مورد عهدة مرقمة",
        supplier_phone=None,
        note=None,
        lines=[InventoryPurchaseLineIn(prod.id, Decimal("2"), Decimal("10.000"))],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("20.000")
    assert sync.refunded_total == Decimal("10.000")


def test_edit_consolidates_two_payments_onto_selected_custody_wallet(db):
    """دفعتان من محفظتين → عند اختيار العهدة تُوحَّد إلى دفعة واحدة عليها."""
    from modules.payments.shift_handoff_service import ensure_main_treasury_payment_method
    from modules.payments.models import PaymentMethodKind
    from modules.payments.service import (
        ensure_supplier_credit_payment_method,
        record_purchase_payment,
    )

    credit = ensure_supplier_credit_payment_method(db)
    cash = ensure_main_treasury_payment_method(db, PaymentMethodKind.CASH)
    custody = ensure_purchase_custody_payment_method(
        db, domain=PaymentMethodDomain.RESTAURANT
    )
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(credit.id),
        supplier="مورد توحيد دفعات",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("100.000")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(custody.id),
        amount=Decimal("40.000"),
        user_id=1,
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(cash.id),
        amount=Decimal("60.000"),
        user_id=1,
    )
    db.flush()

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(custody.id),
        supplier="مورد توحيد دفعات",
        supplier_phone=None,
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("100.000")),
        ],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("100.000")
    assert int(edited.payment_method_id) == int(custody.id)
    assert sync.paid_after == Decimal("100.000")
    remaining = list(
        db.scalars(
            select(PurchasePayment).where(
                PurchasePayment.purchase_id == int(purchase.id)
            )
        ).all()
    )
    assert len(remaining) == 1
    assert Decimal(str(remaining[0].amount)) == Decimal("100.000")
    assert int(remaining[0].payment_method_id) == int(custody.id)
    assert "وُحِّد" in sync.message_ar


def test_edit_refunds_oldest_payment_first_when_two_payments(db):
    """عند تخفيض الإجمالي يُسترد من أقدم دفعة أولاً (الجزئية الأولى)."""
    from modules.payments.shift_handoff_service import ensure_main_treasury_payment_method
    from modules.payments.models import PaymentMethodKind
    from modules.payments.service import (
        ensure_supplier_credit_payment_method,
        record_purchase_payment,
    )

    credit = ensure_supplier_credit_payment_method(db)
    cash = ensure_main_treasury_payment_method(db, PaymentMethodKind.CASH)
    custody = ensure_purchase_custody_payment_method(
        db, domain=PaymentMethodDomain.RESTAURANT
    )
    wh = get_main_warehouse(db)
    prod = _stock_product(db)
    purchase = record_inventory_purchase(
        db,
        payment_method_id=int(credit.id),
        supplier="مورد دفعتين",
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("874.480")),
        ],
        user_id=1,
        warehouse_id=int(wh.id),
        invoice_image_filename="uploads/test_invoice_two_pays.jpg",
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(custody.id),
        amount=Decimal("368.980"),
        user_id=1,
    )
    db.flush()
    record_purchase_payment(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(cash.id),
        amount=Decimal("505.500"),
        user_id=1,
    )
    db.flush()

    edited, sync = edit_inventory_purchase(
        db,
        purchase_id=int(purchase.id),
        payment_method_id=int(credit.id),
        supplier="مورد دفعتين",
        supplier_phone=None,
        note=None,
        lines=[
            InventoryPurchaseLineIn(prod.id, Decimal("1"), Decimal("505.500")),
        ],
        warehouse_id=int(wh.id),
        user_id=1,
    )
    db.flush()
    assert Decimal(str(edited.amount)) == Decimal("505.500")
    assert sync.refunded_total == Decimal("368.980")
    remaining = list(
        db.scalars(
            select(PurchasePayment).where(
                PurchasePayment.purchase_id == int(purchase.id)
            )
        ).all()
    )
    assert len(remaining) == 1
    assert Decimal(str(remaining[0].amount)) == Decimal("505.500")
    assert int(remaining[0].payment_method_id) == int(cash.id)

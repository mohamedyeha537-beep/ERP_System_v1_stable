"""نقل طاولة كاملة / أصناف بين الطاولات مع حماية من فقدان البيانات."""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_table_transfer_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.catalog.models import DiningTable, Product, ProductCategory, ProductKind  # noqa: E402
from modules.hr.models import Employee, EmployeeStatus  # noqa: E402
from modules.hr.pos_pin import hash_pos_pin  # noqa: E402
from modules.sales.models import SaleContext, SaleSource, SaleStatus  # noqa: E402
from modules.sales.service import (  # noqa: E402
    add_line_to_sale,
    create_draft_sale,
    load_sale_with_lines,
)
from modules.sales.table_transfer import (  # noqa: E402
    TableTransferError,
    move_lines_to_table,
    transfer_whole_table,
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


def _table(db, name: str) -> DiningTable:
    t = DiningTable(name_ar=name, capacity=4, sort_order=1, is_active=True)
    db.add(t)
    db.flush()
    return t


def _product(db, *, price: str = "10.000") -> Product:
    cat = ProductCategory(name_ar=f"ق-{uuid.uuid4().hex[:5]}")
    db.add(cat)
    db.flush()
    p = Product(
        name_ar=f"صنف-{uuid.uuid4().hex[:5]}",
        category_id=int(cat.id),
        unit="قطعة",
        kind=ProductKind.FINAL_SELLABLE,
        sell_price=Decimal(price),
        is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _draft_on_table(db, *, user_id: int, table: DiningTable, prices: list[str]):
    sale = create_draft_sale(db, user_id=user_id, source=SaleSource.POS)
    sale.context_type = SaleContext.TABLE
    sale.table_id = table.id
    db.flush()
    for price in prices:
        p = _product(db, price=price)
        add_line_to_sale(db, sale.id, p.id, Decimal("1"), user_id=user_id)
    return load_sale_with_lines(db, sale.id)


def test_transfer_whole_table_keeps_lines_and_total(db):
    t1 = _table(db, "طاولة 1")
    t2 = _table(db, "طاولة 2")
    sale = _draft_on_table(db, user_id=1, table=t1, prices=["10.000", "25.000"])
    assert sale is not None
    before_total = Decimal(str(sale.total))
    before_ids = sorted(ln.id for ln in sale.lines)
    assert before_total == Decimal("35.000")

    moved = transfer_whole_table(
        db,
        source_sale_id=sale.id,
        target_table_id=t2.id,
        user_id=1,
    )
    assert moved.id == sale.id
    assert moved.table_id == t2.id
    assert Decimal(str(moved.total)) == before_total
    assert sorted(ln.id for ln in moved.lines) == before_ids
    assert moved.status == SaleStatus.DRAFT


def test_transfer_whole_table_refuses_occupied_target(db):
    t1 = _table(db, "طاولة أ")
    t2 = _table(db, "طاولة ب")
    src = _draft_on_table(db, user_id=1, table=t1, prices=["10.000"])
    _draft_on_table(db, user_id=1, table=t2, prices=["5.000"])
    with pytest.raises(TableTransferError, match="مشغولة"):
        transfer_whole_table(
            db, source_sale_id=src.id, target_table_id=t2.id, user_id=1
        )
    src2 = load_sale_with_lines(db, src.id)
    assert src2 is not None
    assert src2.table_id == t1.id
    assert Decimal(str(src2.total)) == Decimal("10.000")


def test_move_lines_requires_auth_and_preserves_totals(db):
    t1 = _table(db, "طاولة 10")
    t2 = _table(db, "طاولة 20")
    src = _draft_on_table(db, user_id=1, table=t1, prices=["10.000", "20.000", "30.000"])
    assert src is not None
    line_a, line_b, line_c = src.lines[0], src.lines[1], src.lines[2]

    with pytest.raises(TableTransferError, match="كود|رمز|مشرف"):
        move_lines_to_table(
            db,
            source_sale_id=src.id,
            target_table_id=t2.id,
            line_ids=[line_a.id, line_b.id],
            user_id=1,
            supervisor_pin="",
            transfer_otp="",
        )

    emp = Employee(
        full_name_ar="مشرف اختبار",
        status=EmployeeStatus.ACTIVE,
        is_pos_supervisor=True,
        business_domain="restaurant",
        pos_pin_hash=hash_pos_pin("4321"),
    )
    db.add(emp)
    db.flush()

    dest = move_lines_to_table(
        db,
        source_sale_id=src.id,
        target_table_id=t2.id,
        line_ids=[line_a.id, line_b.id],
        user_id=1,
        supervisor_pin="4321",
        transfer_otp="",
    )
    src_after = load_sale_with_lines(db, src.id)
    dest_after = load_sale_with_lines(db, dest.id)
    assert src_after is not None and dest_after is not None
    assert {ln.id for ln in dest_after.lines} == {line_a.id, line_b.id}
    assert {ln.id for ln in src_after.lines} == {line_c.id}
    assert Decimal(str(dest_after.total)) == Decimal("30.000")
    assert Decimal(str(src_after.total)) == Decimal("30.000")
    assert dest_after.table_id == t2.id
    assert src_after.table_id == t1.id


def test_move_sent_kitchen_lines_refused(db):
    t1 = _table(db, "طاولة 3")
    t2 = _table(db, "طاولة 4")
    src = _draft_on_table(db, user_id=1, table=t1, prices=["10.000", "12.000"])
    assert src is not None
    src.lines[0].kitchen_sent_qty = Decimal("1")
    db.flush()
    emp = Employee(
        full_name_ar="مشرف مطبخ",
        status=EmployeeStatus.ACTIVE,
        is_pos_supervisor=True,
        business_domain="restaurant",
        pos_pin_hash=hash_pos_pin("9999"),
    )
    db.add(emp)
    db.flush()
    with pytest.raises(TableTransferError, match="المطبخ"):
        move_lines_to_table(
            db,
            source_sale_id=src.id,
            target_table_id=t2.id,
            line_ids=[src.lines[0].id],
            user_id=1,
            supervisor_pin="9999",
            transfer_otp="",
        )
    src2 = load_sale_with_lines(db, src.id)
    assert src2 is not None
    assert len(src2.lines) == 2
    assert Decimal(str(src2.total)) == Decimal("22.000")

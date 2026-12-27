"""Verify that changing tender on a receipt is not a treasury transfer."""
import re
import secrets
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from infra.config import get_settings
from infra.db import get_session_factory, reset_engine
from modules.authz.models import User
from modules.gl.models import GlAccount, GlAccountType, GlJournalEntry, GlJournalLine
from modules.gl.posting import post_sale_payment_shadow
from modules.gl.service import activate_production_gl
from modules.payments.models import PaymentMethod, PaymentMethodDomain, PaymentMethodKind, PaymentTransfer, SalePayment
from modules.payments.service import PaymentsError, correct_sale_payment_method, list_payment_methods_for_sale_correction, payment_method_balances_map
from modules.pos_shifts.models import PosShift, PosShiftStatus
from modules.pos_shifts.shift_close_gl import backfill_shift_gl
from modules.sales.models import Sale, SaleStatus
from modules.sales.invoice_actions import sale_allows_payment_correction
from modules.session_activity.models import SessionActivityEvent

AMOUNT = Decimal("108.000")


@pytest.fixture
def world(tmp_path, monkeypatch):
    password = secrets.token_urlsafe(24)
    for key, value in {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'pos.db').as_posix()}",
        "DEFAULT_ADMIN_USERNAME": "testadmin",
        "DEFAULT_ADMIN_PASSWORD": password,
        "SECRET_KEY": secrets.token_hex(32),
        "APP_ENV": "test", "RUN_BACKGROUND_JOBS": "false",
        "SESSION_HTTPS_ONLY": "false", "SYNC_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    reset_engine()
    get_settings.cache_clear()
    from app.main import create_app

    try:
        with TestClient(create_app()) as client:
            factory = get_session_factory()
            with factory.begin() as db:
                uid = db.scalar(select(User.id).where(User.username == "testadmin"))

                # The startup seeds hotel accounts first, so the base chart
                # (1110/1120/1200) may be missing. Ensure they exist for GL tests.
                from modules.gl.models import GlAccount, GlAccountType
                for code, label in [("1110", "خزينة كاش"), ("1120", "مصرف"), ("1200", "ذمم عملاء")]:
                    if not db.scalar(select(GlAccount.id).where(GlAccount.code == code)):
                        db.add(GlAccount(
                            code=code, name_ar=label,
                            account_type=GlAccountType.ASSET,
                            is_system=True, is_active=True, sort_order=0,
                        ))
                db.flush()

                shift = PosShift(user_id=uid, status=PosShiftStatus.OPEN)
                cash, bank = [
                    PaymentMethod(name_ar=f"test-{kind.value}", kind=kind, is_active=True,
                                  business_domain=PaymentMethodDomain.RESTAURANT,
                                  can_receive=True, can_pay=False, can_fund=False)
                    for kind in (PaymentMethodKind.CASH, PaymentMethodKind.BANK)
                ]
                db.add_all([cash, bank, shift])
                db.flush()
                sale = Sale(status=SaleStatus.COMPLETED, total=AMOUNT, pos_shift_id=shift.id)
                db.add(sale)
                db.flush()
                receipt = SalePayment(sale_id=sale.id, amount=AMOUNT, payment_method_id=cash.id)
                db.add(receipt)
                db.flush()
                ids = (uid, shift.id, sale.id, receipt.id, cash.id, bank.id)
            yield client, password, factory, ids
    finally:
        reset_engine()
        get_settings.cache_clear()


def assert_wallets(db, cash, bank, expected_cash):
    balances = payment_method_balances_map(db)
    assert (balances[cash], balances[bank]) == (expected_cash, AMOUNT - expected_cash)
    assert db.scalar(select(func.count()).select_from(PaymentTransfer)) == 0


def enable_receipt_gl(db):
    for code in ("1110", "1120", "1200", "4100"):
        if not db.scalar(select(GlAccount.id).where(GlAccount.code == code)):
            db.add(GlAccount(
                code=code, name_ar=code, is_active=True,
                account_type=GlAccountType.REVENUE if code == "4100" else GlAccountType.ASSET,
            ))
    db.flush()
    activate_production_gl(db)


def test_both_routes_correct_the_same_receipt_then_close_once(world):
    client, password, factory, (uid, shift, sale, receipt, cash, bank) = world
    page = client.get("/auth/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)[1]
    resp = client.post("/auth/login", data={"username": "testadmin", "password": password,
                                            "csrf_token": token}, follow_redirects=False)
    assert resp.status_code == 302
    with factory.begin() as db:
        enable_receipt_gl(db)
        assert {cash, bank} <= {p.id for p in list_payment_methods_for_sale_correction(db)}
    for path, target, param in [
        (f"/pos/order/{sale}/change-payment", bank, "ctx_ok"),
        (f"/pos/shift/{shift}/invoice/{sale}/change-payment", cash, "ok"),
    ]:
        resp = client.post(path, data={"csrf_token": token, "payment_method_id": target}, follow_redirects=False)
        assert resp.status_code == 302
        assert param in parse_qs(urlsplit(resp.headers["location"]).query)
        with factory() as db:
            sp = db.get(SalePayment, receipt)
            assert (sp.payment_method_id, sp.sale_id, sp.amount) == (target, sale, AMOUNT)
            assert_wallets(db, cash, bank, AMOUNT if target == cash else 0)
            assert not db.get(PaymentMethod, bank).can_fund and not db.get(PaymentMethod, cash).can_pay
            assert db.scalar(select(func.count()).select_from(GlJournalEntry)) == 0
    with factory.begin() as db:
        audits = db.scalars(select(SessionActivityEvent).where(
            SessionActivityEvent.entity_type == "sale_payment", SessionActivityEvent.entity_id == receipt
        )).all()
        assert len(audits) == 2 and all(a.actor_user_id == uid for a in audits)
        backfill_shift_gl(db, shift)
        assert backfill_shift_gl(db, shift) == 0
        entry = db.scalar(select(GlJournalEntry).where(GlJournalEntry.idempotency_key == f"sale_payment:{receipt}"))
        assert next(line for line in entry.lines if line.debit).account.code == "1110"


def test_preposted_receipt_reclassifies_only_the_ledger(world, monkeypatch):
    _, _, factory, (uid, _, sale, receipt, cash, bank) = world
    with factory.begin() as db:
        enable_receipt_gl(db)
        post_sale_payment_shadow(db, db.get(SalePayment, receipt))
        for target in (bank, cash, bank):
            correct_sale_payment_method(db, sale, target, user_id=uid)
            expected = AMOUNT if target == cash else 0
            assert_wallets(db, cash, bank, expected)
            nets = dict(db.execute(select(GlAccount.code, func.sum(GlJournalLine.debit - GlJournalLine.credit))
                        .join(GlJournalLine, GlAccount.id == GlJournalLine.account_id)
                        .group_by(GlAccount.code)).all())
            assert (nets.get("1110", 0), nets.get("1120", 0), nets["1200"]) == (expected, AMOUNT-expected, -AMOUNT)
        audits = db.scalar(select(func.count()).select_from(SessionActivityEvent))
        monkeypatch.setattr("modules.gl.posting.post_balanced_entry", lambda *args, **kwargs: None)
        with pytest.raises(PaymentsError):
            correct_sale_payment_method(db, sale, cash, user_id=uid)
        assert db.get(SalePayment, receipt).payment_method_id == bank
        assert db.scalar(select(func.count()).select_from(SessionActivityEvent)) == audits
        assert_wallets(db, cash, bank, 0)


@pytest.mark.parametrize("reason", ["closed", "same", "split", "disabled", "room", "draft", "zero", "not_receive", "not_cashier"])
def test_invalid_swap_has_no_side_effects(world, reason):
    _, _, factory, (uid, shift, sale, receipt, cash, bank) = world
    from modules.hotel.models import HotelRoom, RoomCharge
    with factory.begin() as db:
        target = cash if reason == "same" else bank
        if reason == "closed":
            db.get(PosShift, shift).status = PosShiftStatus.CLOSED
        elif reason == "disabled":
            db.get(PaymentMethod, bank).is_active = False
        elif reason == "draft":
            db.get(Sale, sale).status = SaleStatus.DRAFT
        elif reason == "split":
            db.add(SalePayment(sale_id=sale, amount=1, payment_method_id=bank))
        elif reason == "zero":
            db.get(SalePayment, receipt).amount = 0
        elif reason == "not_receive":
            db.get(PaymentMethod, bank).can_receive = False
        elif reason == "not_cashier":
            db.get(PaymentMethod, bank).business_domain = PaymentMethodDomain.HOTEL
        elif reason == "room":
            room = HotelRoom(number="R-1")
            db.add(room)
            db.flush()
            db.add(RoomCharge(room_id=room.id, sale_id=sale, is_settled=False))
        db.flush()
        if reason in {"closed", "room", "draft", "zero", "same"}:
            assert sale_allows_payment_correction(db, db.get(Sale, sale)) == (reason == "same")
        before = payment_method_balances_map(db)
        with pytest.raises(PaymentsError):
            correct_sale_payment_method(db, sale, target, user_id=uid)
        assert payment_method_balances_map(db) == before
        assert db.get(SalePayment, receipt).payment_method_id == cash

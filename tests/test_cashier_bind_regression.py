"""
Regression: POST /pos/checkout/bind-customer — 500 → 422

Root cause (observed in production log ~line 10230):
  checkout_bind_customer → _bind_checkout_customer
  → attach_customer_to_sale raises CustomersError("اسم العميل مطلوب …")
  when a *new* phone number is submitted with an empty name field.
  The route never caught CustomersError, so the exception propagated
  through every middleware layer and became a 500 Internal Server Error.

Fix: catch CustomersError in checkout_bind_customer, rollback the session,
and return a 422 TemplateResponse with the error message so the HTMX
partial still replaces the customer-fields area cleanly.

Tests are isolated: SQLite in-memory only, no live DB, no real sales.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

@pytest.fixture
def db_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from infra.db import Base
    from infra.model_registry import import_all_models

    import_all_models()
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def test_checkout_retry_via_http_preserves_inputs_and_only_binds_once(db_session, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select
    from app.deps import get_db_session
    from modules.customers.models import Customer
    from modules.payments import router_web as rw
    from modules.sales.models import Sale

    sale = Sale()
    db_session.add(sale)
    db_session.commit()
    app = FastAPI()
    app.include_router(rw.checkout_router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[rw._pos_perm] = lambda: MagicMock()
    monkeypatch.setattr(rw, "require_open_pos_shift", lambda *args: True)
    monkeypatch.setattr(rw, "_get_draft_for_checkout", lambda *args: sale)
    monkeypatch.setattr(rw, "_checkout_loyalty_context", lambda *args: {
        "ctx": "TABLE", "customer": db_session.get(Customer, sale.customer_id),
        "loyalty": {"enabled": False}, "loyalty_quote": None,
    })
    url = "/pos/checkout/bind-customer"
    with TestClient(app) as client:
        fields = {"checkout_phone": "0917000001"}
        invalid = client.post(url, data=fields, headers={"HX-Request": "true"})
        assert invalid.status_code == 422
        assert invalid.headers["HX-Retarget"] == "#checkout-bind-feedback"
        assert "اسم العميل مطلوب" in invalid.text and "<input" not in invalid.text
        assert sale.customer_id is None
        valid = client.post(url, data={**fields, "checkout_name": "اختبار"})
        assert valid.status_code == 200 and 'value="0917000001"' in valid.text
        again = client.post(url, data=fields)
        assert again.status_code == 200 and sale.customer_id is not None
        assert db_session.scalar(select(func.count(Customer.id))) == 1


def test_incomplete_checkout_phone_does_not_swap_or_clear_bind(db_session, monkeypatch):
    """أثناء كتابة الرقم لا يُعاد رسم الحقول — وإلا يُمسح ما كتبه الكاشير."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.deps import get_db_session
    from modules.customers.models import Customer
    from modules.payments import router_web as rw
    from modules.sales.models import Sale

    sale = Sale()
    db_session.add(sale)
    db_session.commit()
    app = FastAPI()
    app.include_router(rw.checkout_router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[rw._pos_perm] = lambda: MagicMock()
    monkeypatch.setattr(rw, "require_open_pos_shift", lambda *args: True)
    monkeypatch.setattr(rw, "_get_draft_for_checkout", lambda *args: sale)
    monkeypatch.setattr(rw, "_checkout_loyalty_context", lambda *args: {
        "ctx": "TABLE", "customer": db_session.get(Customer, sale.customer_id),
        "loyalty": {"enabled": False}, "loyalty_quote": None,
    })
    url = "/pos/checkout/bind-customer"
    with TestClient(app) as client:
        partial = client.post(
            url,
            data={"checkout_phone": "0917"},
            headers={"HX-Request": "true"},
        )
        assert partial.status_code == 204
        assert partial.text == ""
        assert sale.customer_id is None
        one_digit = client.post(
            url,
            data={"checkout_phone": "0"},
            headers={"HX-Request": "true"},
        )
        assert one_digit.status_code == 204
        assert sale.customer_id is None

class TestAttachCustomerToSaleServiceLayer:
    """Unit tests for modules.customers.service.attach_customer_to_sale."""

    def test_new_phone_without_name_raises_customers_error(self, db_session):
        """
        RED → trigger: service raises CustomersError when phone is new and
        name is absent.  This is the exact call site in _bind_checkout_customer
        (router_web.py line 493).
        """
        from modules.customers.service import CustomersError, attach_customer_to_sale
        from modules.sales.models import Sale

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        # Fresh phone that does NOT exist in the DB → customer would be created
        fresh_phone = f"091{uuid.uuid4().int % 10_000_000:07d}"

        with pytest.raises(CustomersError, match="اسم العميل"):
            attach_customer_to_sale(db_session, sale, phone=fresh_phone, name=None)

        db_session.rollback()

    def test_new_phone_without_name_empty_string_raises(self, db_session):
        """Empty-string name must also trigger the guard (name or None → None)."""
        from modules.customers.service import CustomersError, attach_customer_to_sale
        from modules.sales.models import Sale

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        fresh_phone = f"091{uuid.uuid4().int % 10_000_000:07d}"

        with pytest.raises(CustomersError):
            attach_customer_to_sale(db_session, sale, phone=fresh_phone, name="")

        db_session.rollback()

    def test_new_phone_with_name_does_not_raise(self, db_session):
        """Happy path: new phone + name → no exception."""
        from modules.customers.service import attach_customer_to_sale
        from modules.sales.models import Sale

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        fresh_phone = f"091{uuid.uuid4().int % 10_000_000:07d}"
        # Must not raise
        cust = attach_customer_to_sale(
            db_session, sale, phone=fresh_phone, name="اختبار عميل"
        )
        assert cust is not None
        db_session.rollback()

    def test_existing_phone_without_name_does_not_raise(self, db_session):
        """
        Existing customer: name not required because the customer already has one.
        """
        from modules.customers.models import Customer
        from modules.customers.service import attach_customer_to_sale
        from modules.sales.models import Sale

        phone = f"091{uuid.uuid4().int % 10_000_000:07d}"
        existing = Customer(phone=phone, name="عميل قديم", is_active=True)
        db_session.add(existing)
        db_session.flush()

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        # Should not raise even with name=None — customer already exists
        cust = attach_customer_to_sale(db_session, sale, phone=phone, name=None)
        assert cust is not None
        db_session.rollback()

    def test_empty_phone_returns_none_no_customer_bound(self, db_session):
        """Empty phone → no customer is attached, no error."""
        from modules.customers.service import attach_customer_to_sale
        from modules.sales.models import Sale

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        result = attach_customer_to_sale(db_session, sale, phone="", name=None)
        # sale.customer_id stays None
        assert result is None
        db_session.rollback()


# ===========================================================================
# LAYER 2 — Helper: _bind_checkout_customer propagates CustomersError
# ===========================================================================

class TestBindCheckoutCustomerHelper:
    """Unit tests for the private helper _bind_checkout_customer."""

    def test_new_phone_no_name_propagates_customers_error(self, db_session):
        """
        _bind_checkout_customer must NOT swallow CustomersError — it should
        propagate it to the caller (checkout_bind_customer) where it is caught.
        """
        from modules.customers.service import CustomersError
        from modules.payments.router_web import _bind_checkout_customer
        from modules.sales.models import Sale

        sale = Sale()
        db_session.add(sale)
        db_session.flush()

        fresh_phone = f"091{uuid.uuid4().int % 10_000_000:07d}"

        with pytest.raises(CustomersError):
            _bind_checkout_customer(db_session, sale, phone=fresh_phone, name="")

        db_session.rollback()


# ===========================================================================
# LAYER 3 — Route: checkout_bind_customer must NOT return 500
#            on CustomersError — it must return 422 and roll back.
# ===========================================================================

class TestCheckoutBindCustomerRoute:
    """
    Mock-based unit tests for checkout_bind_customer route function.

    These never touch the DB or start a server — they patch the collaborators
    and verify the route's exception-handling contract.
    """

    def _make_mock_request(self):
        """Minimal Request-like mock (only attributes the route reads)."""
        req = MagicMock()
        req.session = {}
        return req

    def _make_mock_sale(self):
        sale = MagicMock()
        sale.id = 1
        sale.customer_id = None
        return sale

    def test_customers_error_is_caught_not_propagated(self):
        """
        CRITICAL regression guard:
        When _bind_checkout_customer raises CustomersError the route must
        catch it and NOT let it propagate (which would cause a 500).
        """
        from modules.customers.service import CustomersError
        from modules.payments import router_web as rw

        mock_db = MagicMock()
        mock_sale = self._make_mock_sale()
        mock_request = self._make_mock_request()

        with (
            patch.object(rw, "require_open_pos_shift", return_value=MagicMock()),
            patch.object(rw, "_get_draft_for_checkout", return_value=mock_sale),
            patch.object(
                rw,
                "_bind_checkout_customer",
                side_effect=CustomersError("اسم العميل مطلوب عند تسجيل عميل جديد بهذا الرقم."),
            ),
            patch.object(rw, "load_sale_with_lines", return_value=mock_sale),
            patch.object(rw, "_checkout_loyalty_context", return_value={}),
            patch.object(rw, "_checkout_financial_preview", return_value={}),
            patch.object(rw, "templates") as mock_templates,
        ):
            mock_templates.TemplateResponse.return_value = MagicMock(status_code=422)

            # Must not raise — previously this raised CustomersError → 500
            response = rw.checkout_bind_customer(
                request=mock_request,
                db=mock_db,
                user=MagicMock(),
                checkout_phone="0917000001",
                checkout_name="",
            )

        # Route must not raise at all; a response object must be returned
        assert response is not None

    def test_db_is_rolled_back_on_customers_error(self):
        """
        When CustomersError is raised, the DB session must be rolled back
        (no partial uncommitted data written to the sale).
        """
        from modules.customers.service import CustomersError
        from modules.payments import router_web as rw

        mock_db = MagicMock()
        mock_sale = self._make_mock_sale()
        mock_request = self._make_mock_request()

        with (
            patch.object(rw, "require_open_pos_shift", return_value=MagicMock()),
            patch.object(rw, "_get_draft_for_checkout", return_value=mock_sale),
            patch.object(
                rw,
                "_bind_checkout_customer",
                side_effect=CustomersError("اسم العميل مطلوب."),
            ),
            patch.object(rw, "load_sale_with_lines", return_value=mock_sale),
            patch.object(rw, "_checkout_loyalty_context", return_value={}),
            patch.object(rw, "_checkout_financial_preview", return_value={}),
            patch.object(rw, "templates"),
        ):
            rw.checkout_bind_customer(
                request=mock_request,
                db=mock_db,
                user=MagicMock(),
                checkout_phone="0917000001",
                checkout_name="",
            )

        # db.rollback() must have been called; db.commit() must NOT have been called
        mock_db.rollback.assert_called_once()
        mock_db.commit.assert_not_called()

    def test_response_uses_422_status_on_customers_error(self):
        """
        The TemplateResponse must be called with status_code=422 so that
        HTMX (and monitoring) can distinguish a client error from a server crash.
        """
        from modules.customers.service import CustomersError
        from modules.payments import router_web as rw

        mock_db = MagicMock()
        mock_sale = self._make_mock_sale()
        mock_request = self._make_mock_request()
        error_msg = "اسم العميل مطلوب عند تسجيل عميل جديد بهذا الرقم."

        with (
            patch.object(rw, "require_open_pos_shift", return_value=MagicMock()),
            patch.object(rw, "_get_draft_for_checkout", return_value=mock_sale),
            patch.object(
                rw,
                "_bind_checkout_customer",
                side_effect=CustomersError(error_msg),
            ),
            patch.object(rw, "load_sale_with_lines", return_value=mock_sale),
            patch.object(rw, "_checkout_loyalty_context", return_value={}),
            patch.object(rw, "_checkout_financial_preview", return_value={}),
            patch.object(rw, "templates") as mock_tpl,
        ):
            mock_tpl.TemplateResponse.return_value = MagicMock(status_code=422)
            rw.checkout_bind_customer(
                request=mock_request,
                db=mock_db,
                user=MagicMock(),
                checkout_phone="0917000001",
                checkout_name="",
            )

        # Verify TemplateResponse was called with status_code=422
        call_kwargs = mock_tpl.TemplateResponse.call_args
        assert call_kwargs is not None, "TemplateResponse was never called"
        kwargs = call_kwargs.kwargs if call_kwargs.kwargs else {}
        args = call_kwargs.args if call_kwargs.args else ()
        status = kwargs.get("status_code") or (args[2] if len(args) > 2 else None)
        assert status == 422, f"Expected status_code=422 on error, got {status!r}"

    def test_error_message_passed_to_template_context(self):
        """
        The Arabic error text from CustomersError must appear in the template
        context so the HTMX partial can display it.
        """
        from modules.customers.service import CustomersError
        from modules.payments import router_web as rw

        mock_db = MagicMock()
        mock_sale = self._make_mock_sale()
        mock_request = self._make_mock_request()
        error_msg = "اسم العميل مطلوب عند تسجيل عميل جديد بهذا الرقم."

        with (
            patch.object(rw, "require_open_pos_shift", return_value=MagicMock()),
            patch.object(rw, "_get_draft_for_checkout", return_value=mock_sale),
            patch.object(
                rw,
                "_bind_checkout_customer",
                side_effect=CustomersError(error_msg),
            ),
            patch.object(rw, "load_sale_with_lines", return_value=mock_sale),
            patch.object(rw, "_checkout_loyalty_context", return_value={}),
            patch.object(rw, "_checkout_financial_preview", return_value={}),
            patch.object(rw, "templates") as mock_tpl,
        ):
            mock_tpl.TemplateResponse.return_value = MagicMock(status_code=422)
            rw.checkout_bind_customer(
                request=mock_request,
                db=mock_db,
                user=MagicMock(),
                checkout_phone="0917000001",
                checkout_name="",
            )

        call_kwargs = mock_tpl.TemplateResponse.call_args
        assert call_kwargs is not None
        # Second positional arg (or "context" kwarg) is the template context dict
        ctx = call_kwargs.args[1] if len(call_kwargs.args) > 1 else call_kwargs.kwargs.get("context", {})
        assert "bind_error" in ctx, "bind_error key missing from template context"
        assert error_msg in ctx["bind_error"]

    def test_happy_path_commits_and_does_not_set_bind_error(self):
        """
        Verify the success path is not accidentally broken: db.commit() is
        called and no bind_error key appears in the template context.
        """
        from modules.payments import router_web as rw

        mock_db = MagicMock()
        mock_sale = self._make_mock_sale()
        mock_request = self._make_mock_request()

        with (
            patch.object(rw, "require_open_pos_shift", return_value=MagicMock()),
            patch.object(rw, "_get_draft_for_checkout", return_value=mock_sale),
            patch.object(rw, "_bind_checkout_customer"),  # no side_effect → success
            patch.object(rw, "load_sale_with_lines", return_value=mock_sale),
            patch.object(rw, "_checkout_loyalty_context", return_value={}),
            patch.object(rw, "_checkout_financial_preview", return_value={}),
            patch.object(rw, "templates") as mock_tpl,
        ):
            mock_tpl.TemplateResponse.return_value = MagicMock(status_code=200)
            rw.checkout_bind_customer(
                request=mock_request,
                db=mock_db,
                user=MagicMock(),
                checkout_phone="0917000001",
                checkout_name="عميل اختبار",
            )

        mock_db.commit.assert_called_once()
        mock_db.rollback.assert_not_called()

        call_kwargs = mock_tpl.TemplateResponse.call_args
        ctx = call_kwargs.args[1] if len(call_kwargs.args) > 1 else call_kwargs.kwargs.get("context", {})
        assert "bind_error" not in ctx, "bind_error must not appear in success context"

from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
import time
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.dashboard_stats import collect as collect_dashboard_stats
from app.csrf import CsrfMiddleware
from app.rate_limit import RateLimitMiddleware
from app.security_headers import SecurityHeadersMiddleware
from app.uploads_router import router as uploads_router
from app.deps import get_current_user
from app.jinja_env import templates
from infra.config import get_settings
from infra.db import get_engine
from infra.schema_bootstrap import bootstrap_schema
from modules.authz.router_web import admin_router, router as auth_router
from modules.authz.service import (
    ensure_demo_users,
    ensure_purchases_clerk_demo_user,
    ensure_treasury_clerk_login_user,
    seed_if_empty,
    sync_permissions,
    user_has_permission,
)
from modules.backup.router_web import router as backup_router
from modules.catalog.categories_router import router as categories_router
from modules.catalog.import_export_router import router as catalog_import_router
from modules.catalog.router_web import router as catalog_router
from modules.catalog.service import ensure_default_units
from modules.integration.router_api import router as integration_router
from modules.sync.router_api import router as sync_api_router
from modules.sync.router_api import web_router as sync_admin_router
from modules.sync.scheduler import start_scheduler
from modules.inventory.router_web import router as inventory_router
from modules.inventory.warehouses_router import router as warehouses_router
from modules.admin.schema_fix_router import router as schema_fix_router
from modules.alerts.router_web import router as alerts_router
from modules.payments.asset_edit_router import router as asset_edit_router
from modules.payments.purchase_edit_router import router as purchase_edit_router
from modules.payments.purchase_order_router import router as purchase_orders_router
from modules.payments.consumable_categories_router import (
    router as consumable_categories_router,
)
from modules.payments.router_web import (
    assets_router as payments_assets_router,
    checkout_router as payments_checkout_router,
    expenses_router as payments_expenses_router,
    purchases_router as payments_purchases_router,
    recurring_router as payments_recurring_router,
    consumables_router as payments_consumables_router,
    router as payments_admin_router,
)
from modules.payments.service import ensure_default_payment_methods, ensure_hotel_treasury_payment_methods
from modules.reporting.router_web import router as reporting_router
from modules.receivables.router_web import router as receivables_router
from modules.payables.router_web import router as payables_router
from modules.suppliers.router_web import router as suppliers_router
from modules.kds.departments_router import router as kitchen_departments_router
from modules.kds.router_web import router as kds_router
from modules.printing.router_api import router as print_agent_api_router
from modules.printing.router_web import router as printing_admin_router
from modules.hr.router_web import (
    advances_router as hr_advances_router,
    attendance_router as hr_attendance_router,
    bonuses_router as hr_bonuses_router,
    deductions_router as hr_deductions_router,
    departments_router as hr_departments_router,
    employees_router as hr_employees_router,
    payroll_router as hr_payroll_router,
    work_shifts_router as hr_work_shifts_router,
)
from modules.hr.meal_router import router as hr_meal_router
from modules.hotel.router_web import (
    rooms_router as hotel_rooms_router,
    settle_router as hotel_settle_router,
)
from modules.hotel.laundry_router import (
    laundry_admin_router,
    laundry_router,
)
from modules.hotel.router_bookings import bookings_router as hotel_bookings_router
from modules.hotel.router_housekeeping_public import (
    hk_public_router as hotel_hk_public_router,
)
from modules.hotel.router_shifts import shifts_router as hotel_shifts_router
from modules.hotel.reports_shifts_router import router as hotel_shift_reports_router
from modules.hotel.router_portal import stay_api as hotel_stay_api_router
from modules.hotel.router_portal import stay_router as hotel_stay_router
from modules.hotel.router_store import suites_api as hotel_suites_api_router
from modules.hotel.router_store import suites_router as hotel_suites_router
from modules.customers.router_web import (
    router as customers_admin_router,
    loyalty_router as loyalty_settings_router,
)
from modules.customers.export_router import router as customers_export_router
from modules.customers.wallet_topup_router import router as wallet_topup_router
from modules.customers.hotel_customers_router import router as hotel_customers_router
from modules.delivery.router_web import router as delivery_router
from modules.branding.router_web import router as branding_router
from modules.web_marketing.router_web import router as web_marketing_router
from modules.web_marketing.router_api import router as web_analytics_api_router
from modules.web_marketing.router_public import router as web_seo_public_router
from modules.seo.router_api import router as seo_agent_api_router
from modules.seo.router_web import router as seo_admin_router
from modules.marketing_room.router_api import router as marketing_room_api_router
from modules.marketing_room.router_web import router as marketing_room_admin_router
from modules.refunds.router_web import router as refunds_router
from modules.sales.invoice_edit_router import router as sales_invoice_edit_router
from modules.pos_shifts.router_web import router as pos_shifts_router
from modules.pos_shifts.reports_router import router as pos_shift_reports_router
from modules.admin_shifts_router import router as admin_shifts_router
from modules.session_activity.router_web import router as session_activity_router
from modules.pos_shifts.expense_categories_router import router as shift_expense_categories_router
from modules.payments.pay_categories_router import router as treasury_pay_categories_router
from modules.payments.shift_variances_router import router as shift_variances_router
from modules.payments.treasury_desk_router import router as treasury_desk_router
from modules.sales.router_web import router as pos_router
from modules.gl.router_web import router as gl_router
from modules.settings.router_web import router as settings_router
from modules.messaging.router_web import router as messaging_router
from modules.notifications.admin_routes import router as notifications_router
from modules.dashboard_notify.router_web import router as activity_hub_router
from modules.messaging.router_api import router as messaging_api_router
from modules.messaging.router_inbox import router as messaging_inbox_router
from modules.messaging.router_web_chat import admin_router as web_chat_admin_router
from modules.messaging.router_web_chat import api_router as web_chat_api_router
from modules.messaging.router_web_chat import router as web_chat_router
from modules.shop.router_web import api_router as shop_api_router
from modules.shop.router_web import router as shop_router
from modules.order_qr.router_web import (
    admin_router as order_qr_admin_router,
    api_router as order_qr_api_router,
    router as order_qr_router,
)
from modules.tables.router_web import router as tables_router
from modules.settings.service import ensure_default_settings
from sqlalchemy.orm import sessionmaker


@asynccontextmanager
async def lifespan(app: FastAPI):
    import sys

    print("DB bootstrap starting... (wait for Application startup complete)", flush=True)
    import modules.authz.models  # noqa: F401
    import modules.catalog.models  # noqa: F401
    import modules.inventory.models  # noqa: F401
    import modules.payments.models  # noqa: F401
    import modules.payments.shift_variance_models  # noqa: F401
    import modules.payments.shift_handover_models  # noqa: F401
    import modules.payments.treasury_session_models  # noqa: F401
    import modules.payments.purchase_advance_models  # noqa: F401
    import modules.sales.models  # noqa: F401
    import modules.settings.models  # noqa: F401
    import modules.hr.models  # noqa: F401
    import modules.hotel.models  # noqa: F401
    import modules.hotel.booking_models  # noqa: F401
    import modules.hotel.company_agreement_models  # noqa: F401
    import modules.hotel.laundry_models  # noqa: F401
    import modules.hotel.shift_models  # noqa: F401
    import modules.customers.models  # noqa: F401
    import modules.delivery.models  # noqa: F401
    import modules.refunds.models  # noqa: F401
    import modules.pos_shifts.models  # noqa: F401
    import modules.printing.models  # noqa: F401
    import modules.dashboard_notify.models  # noqa: F401
    import modules.kds.models  # noqa: F401
    import modules.messaging.models  # noqa: F401
    import modules.notifications.models  # noqa: F401
    import modules.gl.models  # noqa: F401
    import modules.shop.models  # noqa: F401
    import modules.sync.models  # noqa: F401
    import modules.web_marketing.models  # noqa: F401
    import modules.seo.models  # noqa: F401
    import modules.marketing_room.models  # noqa: F401
    import modules.security.supervisor_otp  # noqa: F401

    engine = get_engine()
    settings = get_settings()
    from infra.startup_lock import try_advisory_lock

    upload_root = Path(__file__).resolve().parent / "static" / "uploads" / "products"
    upload_root.mkdir(parents=True, exist_ok=True)
    purchase_inv_root = Path(__file__).resolve().parent / "static" / "uploads" / "purchases"
    purchase_inv_root.mkdir(parents=True, exist_ok=True)
    (purchase_inv_root / "supplier_invoices").mkdir(parents=True, exist_ok=True)
    (purchase_inv_root / "payment_receipts").mkdir(parents=True, exist_ok=True)
    branding_root = Path(__file__).resolve().parent / "static" / "uploads" / "branding"
    branding_root.mkdir(parents=True, exist_ok=True)

    # قفل تسلسلي بين عمال uvicorn — البذور idempotent
    with try_advisory_lock(engine, "baytak_startup_seed", timeout_sec=120) as _seed_lock:
        if settings.bootstrap_create_all:
            bootstrap_schema(engine)
        else:
            try:
                from infra.schema_bootstrap import ensure_schema_patched

                ensure_schema_patched()
            except Exception as exc:
                print(f"WARN schema patch at startup: {exc}", flush=True)
        try:
            from infra.catalog_schema import repair_catalog_schema

            added = repair_catalog_schema(engine)
            if added:
                print(f"Catalog schema repaired at startup: {added}", flush=True)
        except Exception as exc:
            print(f"WARN catalog schema repair at startup: {exc}", flush=True)
        try:
            from modules.seo.schema_ensure import ensure_seo_entity_columns

            seo_cols = ensure_seo_entity_columns(engine)
            if seo_cols:
                print(f"SEO entity columns added: {seo_cols}", flush=True)
        except Exception as exc:
            print(f"WARN SEO schema ensure at startup: {exc}", flush=True)
        try:
            from modules.marketing_room.schema_ensure import ensure_marketing_room_schema

            ensure_marketing_room_schema(engine)
        except Exception as exc:
            print(f"WARN marketing_room schema ensure: {exc}", flush=True)
        try:
            from modules.order_qr.schema_ensure import ensure_order_qr_schema

            oq_cols = ensure_order_qr_schema(engine)
            if oq_cols:
                print(f"Order QR schema added: {oq_cols}", flush=True)
        except Exception as exc:
            print(f"WARN order_qr schema ensure: {exc}", flush=True)
        Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        db = Session()
        try:
            seed_if_empty(db)
            sync_permissions(db)
            ensure_demo_users(db)
            ensure_purchases_clerk_demo_user(db)
            ensure_treasury_clerk_login_user(db)
            db.commit()
            ensure_default_units(db)
            ensure_default_settings(db)
            from modules.security.supervisor_otp import ensure_hotel_guest_refund_otp_off

            ensure_hotel_guest_refund_otp_off(db)
            from modules.sales.order_policy import ensure_order_policy_defaults

            ensure_order_policy_defaults(db)
            ensure_default_payment_methods(db)
            ensure_hotel_treasury_payment_methods(db)
            from modules.hr.meal_allowance import ensure_staff_meal_payment_method

            ensure_staff_meal_payment_method(db)
            from modules.catalog.staff_consumption import ensure_staff_consumption_products

            ensure_staff_consumption_products(db)
            from modules.platform.module_registry import ensure_default_modules

            ensure_default_modules(db)
            from modules.hotel.booking_service import (
                ensure_default_cancellation_policy,
                ensure_default_property,
                ensure_default_room_types,
            )

            ensure_default_property(db)
            ensure_default_room_types(db)
            ensure_default_cancellation_policy(db)
            from modules.hotel.rate_plans import ensure_default_rate_plans

            ensure_default_rate_plans(db)
            from modules.hotel.checkin_stay import ensure_checkin_stay_policy_defaults

            ensure_checkin_stay_policy_defaults(db)
            from modules.hotel.late_checkout import ensure_late_checkout_policy_defaults

            ensure_late_checkout_policy_defaults(db)
            db.commit()
            from modules.payments.service import (
                ensure_owner_equity_payment_methods,
                ensure_supplier_credit_payment_method,
            )

            ensure_supplier_credit_payment_method(db)
            ensure_owner_equity_payment_methods(db)
            from modules.payments.shift_handoff_service import ensure_main_treasury_payment_methods

            ensure_main_treasury_payment_methods(db)
            from modules.inventory.service import ensure_main_warehouse

            ensure_main_warehouse(db)
            from modules.kds.sections_seed import (
                ensure_default_kitchen_sections,
                sync_catalog_kitchen_routing,
            )

            ensure_default_kitchen_sections(db)
            sync_catalog_kitchen_routing(db)
            from modules.messaging.seed import ensure_messaging_defaults

            ensure_messaging_defaults(db)
            from modules.notifications.seed import ensure_notification_defaults

            ensure_notification_defaults(db)
            from modules.gl.seed import ensure_default_chart_of_accounts, ensure_default_fiscal_year

            ensure_default_chart_of_accounts(db)
            ensure_default_fiscal_year(db)
            from modules.hr.zkbio_config import zkbio_install_detected
            from modules.settings.service import get_setting, set_setting

            if zkbio_install_detected() and get_setting(db, "zk_sync_enabled") == "0":
                if not get_setting(db, "zk_last_sync_at"):
                    set_setting(db, "zk_sync_enabled", "1")
            db.commit()
        finally:
            db.close()

    import threading

    from infra.background import with_db
    from infra.startup_lock import run_once_per_cluster

    def _messaging_worker() -> None:
        import time as _time

        while True:
            interval = 30
            try:
                with with_db() as db:
                    from modules.messaging.outbox import (
                        pending_outbox_count,
                        process_outbox_batch,
                    )
                    from modules.settings.service import get_bool, get_int

                    interval = max(
                        5, get_int(db, "messaging_worker_interval_seconds", 15)
                    )
                    if get_bool(db, "messaging_enabled", False) and get_bool(
                        db, "messaging_outbox_worker_enabled", True
                    ):
                        sent = process_outbox_batch(db)
                        db.commit()
                        if sent > 0:
                            interval = min(interval, 5)
                        elif pending_outbox_count(db) > 0:
                            interval = min(interval, 5)
                    if get_bool(db, "notifications_enabled", True):
                        from modules.notifications.worker import run_cycle

                        run_cycle(db)
                        db.commit()
            except Exception:
                pass
            _time.sleep(interval)

    def _zk_sync_worker() -> None:
        import time as _time

        while True:
            interval = 30
            try:
                with with_db() as db:
                    from modules.hr.zkbio_config import zkbio_install_detected
                    from modules.hr.zkbio_sync import sync_zkbio_punches
                    from modules.settings.service import get_bool, get_int

                    interval = max(15, get_int(db, "zk_sync_interval_seconds", 30))
                    if get_bool(db, "zk_sync_enabled", zkbio_install_detected()):
                        sync_zkbio_punches(db)
                        db.commit()
            except Exception:
                pass
            _time.sleep(interval)

    def _backup_worker() -> None:
        import logging
        import time as _time

        log = logging.getLogger("pos.backup")
        _time.sleep(90)
        while True:
            try:
                with with_db() as db:
                    from modules.backup.auto_backup import run_if_due

                    note = run_if_due(db)
                    if note:
                        db.commit()
            except Exception:
                log.exception("automatic backup cycle failed")
            _time.sleep(900)

    def _start_background_jobs() -> None:
        threading.Thread(
            target=_messaging_worker, daemon=True, name="messaging-outbox"
        ).start()
        threading.Thread(target=_zk_sync_worker, daemon=True, name="zkbio-sync").start()
        threading.Thread(target=_backup_worker, daemon=True, name="auto-backup").start()
        # تشغيل مزامنة أوفلاين/أونلاين
        start_scheduler()

    if settings.run_background_jobs:
        # عامل واحد فقط يشغّل الخلفيات عبر العنقود
        run_once_per_cluster(
            engine,
            "baytak_background_jobs",
            _start_background_jobs,
            label="background-jobs",
        )
    else:
        print("Background jobs disabled (RUN_BACKGROUND_JOBS=false)", flush=True)

    yield


def _warn_insecure_settings(settings) -> None:
    weak_secret_markers = ("change-me", "changeme", "replace-me", "dev-secret")
    sk = (settings.secret_key or "").strip().lower()
    if any(m in sk for m in weak_secret_markers):
        print(
            "WARN SECURITY: SECRET_KEY يبدو افتراضياً — غيّره قبل الإنتاج (openssl rand -hex 32).",
            flush=True,
        )
    weak_admin = {"admin123", "admin", "password", "12345678"}
    if (settings.default_admin_password or "").strip().lower() in weak_admin:
        print(
            "WARN SECURITY: DEFAULT_ADMIN_PASSWORD ضعيف — غيّره فور التثبيت.",
            flush=True,
        )
    if settings.app_env == "production":
        if not settings.session_https_only:
            print(
                "WARN SECURITY: APP_ENV=production لكن SESSION_HTTPS_ONLY=false — فعّل HTTPS للكوكيز.",
                flush=True,
            )
        if (settings.session_same_site or "").lower() != "strict":
            print(
                "WARN SECURITY: APP_ENV=production — يُفضّل SESSION_SAMESITE=strict.",
                flush=True,
            )
        if settings.seed_demo_users:
            print("WARN SECURITY: SEED_DEMO_USERS=true في الإنتاج — عطّله.", flush=True)
        sync_key = (getattr(settings, "online_sync_api_key", None) or "").strip()
        if sync_key and not settings.online_sync_require_hmac:
            print(
                "WARN SECURITY: مفتاح المزامنة مضبوط لكن ONLINE_SYNC_REQUIRE_HMAC=false — فعّل HMAC في الإنتاج.",
                flush=True,
            )
        if sync_key and not (settings.online_sync_ip_allowlist or "").strip():
            print(
                "WARN SECURITY: ONLINE_SYNC_IP_ALLOWLIST فارغ مع مفتاح مزامنة — قيّد عناوين IP.",
                flush=True,
            )
        if (settings.integration_api_key or "").strip() and not (
            settings.integration_api_ip_allowlist or ""
        ).strip():
            print(
                "WARN SECURITY: INTEGRATION_API_KEY مضبوط بدون IP allowlist.",
                flush=True,
            )


def create_app():
    settings = get_settings()
    _warn_insecure_settings(settings)
    docs_url = "/docs" if settings.show_docs else None
    redoc_url = "/redoc" if settings.show_docs else None
    openapi_url = "/openapi.json" if settings.show_docs else None
    app = FastAPI(
        title="نقطة البيع",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )
    # تطبيق خفيف لمسار المزامنة — بدون Session/BaseHTTPMiddleware (انظر app/sync_asgi.py)
    sync_api_app = FastAPI(title="POS Sync API", docs_url=None, redoc_url=None, openapi_url=None)

    _SKIP_STATE_PREFIXES = ("/static/", "/uploads/")
    # مسارات خفيفة: لا تحمّل branding الثقيل (استطلاعات الهيدر / APIs متكررة)
    _LIGHT_STATE_PREFIXES = (
        "/pos/live",
        "/pos/web-chat-rails",
        "/pos/kds-rejected",
        "/shop",
        "/api/shop",
        "/suites",
        "/api/suites",
        "/stay/my",
        "/api/web-analytics",
        # /api/sync يُعالَج عبر SyncApiDispatch قبل هذا الـ middleware
        "/api/sync",
        "/admin/activity/api",
        "/admin/sync/status",
    )

    _BRAND_CACHE_TTL = 180.0  # kept for compatibility; TTL lives in runtime_cache
    from app.user_cache import cache_drop_stale, cache_get, cache_set
    from modules.branding.runtime_cache import brand_cache_get, brand_cache_set

    # =====================================================================
    # ترتيب الـ middlewares في FastAPI: الأخير المُضاف يُنفَّذ أولاً عند
    # دخول الطلب. لذا نضيف middleware تحميل المستخدم *قبل* SessionMiddleware
    # حتى يُنفَّذ SessionMiddleware أولاً ويُتيح request.session لدينا.
    # =====================================================================
    @app.middleware("http")
    async def _attach_request_state(request: Request, call_next):
        """يحمّل المستخدم الحالي + اسم المتجر إلى request.state.

        يُستخدم في القوالب عبر دوال `current_user`/`has_perm`/`store_name`
        المعرَّفة كـ globals في `app/jinja_env.py`.
        """
        path = request.url.path
        if path.startswith(_SKIP_STATE_PREFIXES):
            return await call_next(request)

        def _after_user_redirect():
            user = getattr(request.state, "current_user", None)
            if not user:
                return None
            from fastapi.responses import RedirectResponse
            from modules.authz.domain_scope import domain_scope_redirect_path

            target = domain_scope_redirect_path(user, request.url.path)
            if target and request.url.path != target:
                return RedirectResponse(target, status_code=302)
            return None

        request.state.current_user = None
        request.state.store_name = "نقطة البيع"
        request.state.brand = None
        request.state._user_attached = True
        light = any(path.startswith(p) for p in _LIGHT_STATE_PREFIXES)
        try:
            uid = (
                request.session.get("user_id")
                if hasattr(request, "session") and "user_id" in request.session
                else None
            )
            if light and not uid:
                return await call_next(request)

            # مسار خفيف + مستخدم مخزّن مؤقتاً: بدون فتح جلسة قاعدة بيانات
            if light and uid:
                uid_i = int(uid)
                cached_u = cache_get(uid_i)
                if cached_u is not None:
                    request.state.current_user = cached_u
                    bounced = _after_user_redirect()
                    if bounced is not None:
                        return bounced
                    return await call_next(request)

            from infra.db import get_session_factory
            from modules.authz.models import User as _User
            from modules.settings.service import get_setting

            Session = get_session_factory()
            db = Session()
            try:
                u = None
                if uid:
                    uid_i = int(uid)
                    cached_u = cache_get(uid_i)
                    if cached_u is not None:
                        u = cached_u
                        request.state.current_user = u
                    else:
                        u = db.get(_User, uid_i)
                        if u is not None and u.is_active:
                            for _role in u.roles:
                                _ = list(_role.permissions)
                            _ = list(getattr(u, "permission_grants", None) or [])
                            _ = list(getattr(u, "permission_denies", None) or [])
                            request.state.current_user = u
                            cache_set(uid_i, u)
                        else:
                            u = None
                            cache_drop_stale(uid_i)
                if not light:
                    try:
                        from modules.branding.service import (
                            apply_restaurant_branding_to_request,
                            resolve_active_branding,
                        )

                        session = (
                            request.session
                            if hasattr(request, "session")
                            else None
                        )
                        path = request.url.path or ""
                        # فواتير نقطة البيع دائماً بهوية المطعم (روف) — حتى في وضع الفندق
                        force_restaurant = (
                            path.startswith("/pos/receipt")
                            or path.startswith("/pos/prebill")
                            or path.startswith("/pos/refund/receipt")
                        )
                        if force_restaurant:
                            brand = apply_restaurant_branding_to_request(request, db)
                        else:
                            from modules.platform.business_domain import (
                                SESSION_VIEW_MODE_KEY,
                            )

                            view_mode = ""
                            if session is not None:
                                view_mode = str(
                                    session.get(SESSION_VIEW_MODE_KEY) or ""
                                ).strip().lower()
                            brand_key = f"{getattr(u, 'id', 0)}:{view_mode}"
                            brand = brand_cache_get(brand_key)
                            if brand is None:
                                brand = resolve_active_branding(
                                    db, user=u, session=session
                                )
                                brand_cache_set(brand_key, brand)
                            request.state.brand = brand
                            request.state.store_name = brand.get("pos_label") or get_setting(
                                db, "store_name", "نقطة البيع"
                            )
                    except Exception:
                        request.state.brand = None
                        try:
                            request.state.store_name = get_setting(
                                db, "store_name", "نقطة البيع"
                            )
                        except Exception:
                            pass
            finally:
                db.close()
        except Exception:
            pass
        bounced = _after_user_redirect()
        if bounced is not None:
            return bounced
        return await call_next(request)

    @app.middleware("http")
    async def _domain_scope_guard(request: Request, call_next):
        """يحصر موظف الفندق/المطعم في مسارات مجاله."""
        from fastapi.responses import RedirectResponse
        from modules.authz.domain_scope import domain_scope_redirect_path

        user = getattr(request.state, "current_user", None)
        if user:
            target = domain_scope_redirect_path(user, request.url.path)
            if target and request.url.path != target:
                return RedirectResponse(target, status_code=302)
        return await call_next(request)

    @app.middleware("http")
    async def _cashier_kiosk_guard(request: Request, call_next):
        """يحصر حساب الكاشير في شاشة نقطة البيع فقط."""
        from fastapi.responses import RedirectResponse
        from modules.authz.kiosk import is_cashier_kiosk_user, kiosk_allowed_path

        user = getattr(request.state, "current_user", None)
        if user and is_cashier_kiosk_user(user):
            if not kiosk_allowed_path(request.url.path):
                return RedirectResponse("/pos", status_code=302)
        return await call_next(request)

    @app.middleware("http")
    async def _laundry_kiosk_guard(request: Request, call_next):
        """يحصر حساب موظف المغسلة في جلسة المغسلة فقط."""
        from fastapi.responses import RedirectResponse
        from modules.authz.kiosk import is_laundry_kiosk_user, laundry_kiosk_allowed_path

        user = getattr(request.state, "current_user", None)
        if user and is_laundry_kiosk_user(user):
            if not laundry_kiosk_allowed_path(request.url.path):
                return RedirectResponse("/laundry", status_code=302)
        return await call_next(request)

    @app.middleware("http")
    async def _hotel_nav_badges(request: Request, call_next):
        """يحسب شارات تنقل الفندق لمسارات الاستقبال.

        يُنفَّذ هذا الـ middleware قبل تحميل المستخدم أحياناً؛ لذلك لا نعتمد
        على current_user — العدّ تشغيلي وليس خاصاً بمستخدم.
        """
        path = request.url.path or ""
        if (
            request.method == "GET"
            and (
                path.startswith("/admin/hotel") or path.startswith("/hotel/settle")
            )
            and not path.endswith((".json", ".js", ".css", ".map"))
        ):
            try:
                from infra.db import get_session_factory
                from modules.hotel.nav_badges import hotel_nav_badge_counts

                Session = get_session_factory()
                db = Session()
                try:
                    request.state.hotel_nav_badges = hotel_nav_badge_counts(db)
                finally:
                    db.close()
            except Exception:
                request.state.hotel_nav_badges = {}
        return await call_next(request)

    @app.middleware("http")
    async def _dashboard_info_section_seen(request: Request, call_next):
        """Disabled: no COMMIT on GET. Mark-seen via activity hub POST only."""
        return await call_next(request)

    # SessionMiddleware يجب أن يُضاف بعد المخصَّص ليُنفَّذ أولاً
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(RateLimitMiddleware)
    from app.perf_middleware import PerformanceMiddleware, install_sqlalchemy_query_counter

    app.add_middleware(PerformanceMiddleware)
    # عدّ استعلامات SQL دائماً (لـ slow_request في الإنتاج؛ خفيف)
    try:
        from infra.db import get_engine as _ge

        install_sqlalchemy_query_counter(_ge())
    except Exception:
        pass
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie=settings.session_cookie_name,
        max_age=settings.session_max_age,
        same_site=settings.session_same_site,  # type: ignore[arg-type]
        https_only=settings.session_https_only,
    )

    static_dir = Path(__file__).resolve().parent / "static"
    static_dir.mkdir(exist_ok=True)
    uploads_dir = static_dir / "uploads"
    uploads_dir.mkdir(exist_ok=True)
    app.include_router(uploads_router)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.middleware("http")
    async def _cache_static_assets(request: Request, call_next):
        """تخزين مؤقت للمتصفح لملفات CSS/JS/خطوط — يقلّل زمن التنقل كثيراً."""
        response = await call_next(request)
        path = request.url.path or ""
        if path.startswith("/static/") and response.status_code == 200:
            # خطوط وصور ثابتة لفترة أطول؛ باقي الأصول يوم واحد
            if "/fonts/" in path or path.endswith((".woff2", ".woff", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico")):
                response.headers["Cache-Control"] = "public, max-age=2592000, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    app.add_middleware(SecurityHeadersMiddleware)

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(admin_shifts_router)
    app.include_router(session_activity_router)
    app.include_router(catalog_router)
    app.include_router(categories_router, prefix="/catalog")
    app.include_router(catalog_import_router, prefix="/catalog")
    app.include_router(inventory_router)
    app.include_router(warehouses_router)
    app.include_router(pos_router)
    app.include_router(pos_shifts_router)
    app.include_router(pos_shift_reports_router)
    app.include_router(shift_expense_categories_router)
    app.include_router(treasury_pay_categories_router)
    app.include_router(shift_variances_router)
    app.include_router(treasury_desk_router)
    app.include_router(reporting_router)
    app.include_router(receivables_router)
    app.include_router(payables_router)
    app.include_router(suppliers_router)
    app.include_router(delivery_router)
    app.include_router(integration_router)
    sync_api_app.include_router(sync_api_router)
    app.include_router(sync_api_router)
    app.include_router(sync_admin_router)
    app.include_router(settings_router)
    app.include_router(schema_fix_router)
    app.include_router(gl_router)
    app.include_router(payments_admin_router)
    app.include_router(payments_purchases_router)
    app.include_router(purchase_orders_router)
    app.include_router(payments_expenses_router)
    app.include_router(payments_assets_router)
    app.include_router(payments_consumables_router)
    app.include_router(consumable_categories_router)
    app.include_router(asset_edit_router)
    app.include_router(purchase_edit_router)
    app.include_router(payments_recurring_router)
    app.include_router(payments_checkout_router)
    app.include_router(alerts_router)
    app.include_router(messaging_router)
    app.include_router(notifications_router)
    app.include_router(activity_hub_router)
    app.include_router(messaging_inbox_router)
    app.include_router(messaging_api_router)
    app.include_router(web_chat_router)
    app.include_router(web_chat_api_router)
    app.include_router(web_chat_admin_router)
    app.include_router(shop_router)
    app.include_router(shop_api_router)
    app.include_router(order_qr_router)
    app.include_router(order_qr_api_router)
    app.include_router(order_qr_admin_router)
    app.include_router(tables_router)
    app.include_router(kds_router)
    app.include_router(kitchen_departments_router)
    app.include_router(printing_admin_router)
    app.include_router(print_agent_api_router)
    app.include_router(backup_router)
    app.include_router(hr_employees_router)
    app.include_router(hr_departments_router)
    app.include_router(hr_work_shifts_router)
    app.include_router(hr_attendance_router)
    app.include_router(hr_payroll_router)
    app.include_router(hr_bonuses_router)
    app.include_router(hr_deductions_router)
    app.include_router(hr_advances_router)
    app.include_router(hr_meal_router)
    app.include_router(hotel_rooms_router)
    app.include_router(hotel_bookings_router)
    app.include_router(hotel_hk_public_router)
    app.include_router(hotel_shifts_router)
    app.include_router(hotel_shift_reports_router)
    app.include_router(hotel_stay_router)
    app.include_router(hotel_stay_api_router)
    app.include_router(hotel_suites_router)
    app.include_router(hotel_suites_api_router)
    app.include_router(hotel_settle_router)
    app.include_router(laundry_router)
    app.include_router(laundry_admin_router)
    app.include_router(customers_export_router)
    app.include_router(customers_admin_router)
    app.include_router(wallet_topup_router)
    app.include_router(hotel_customers_router)
    app.include_router(loyalty_settings_router)
    app.include_router(branding_router)
    app.include_router(web_marketing_router)
    app.include_router(web_analytics_api_router)
    app.include_router(web_seo_public_router)
    app.include_router(seo_agent_api_router)
    app.include_router(seo_admin_router)
    app.include_router(marketing_room_api_router)
    app.include_router(marketing_room_admin_router)
    app.include_router(refunds_router)
    app.include_router(sales_invoice_edit_router)

    from sqlalchemy.exc import OperationalError, ProgrammingError
    from modules.hotel.shift_session import HotelShiftRedirectNeeded

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError):
        """عرض رسالة عربية بدل JSON الخام في نماذج الويب."""
        path = request.url.path or ""
        accept = (request.headers.get("accept") or "").lower()
        wants_html = "text/html" in accept or "*/*" in accept or not accept
        if path == "/auth/login" and wants_html:
            return RedirectResponse("/auth/login?e=csrf", status_code=303)
        # مستخدم مسجّل: لا ترسل لشاشة الدخول بسبب خطأ تحقق في نموذج
        if wants_html and not path.startswith("/api/"):
            if request.session.get("user_id"):
                if path.startswith("/pos"):
                    return RedirectResponse(
                        "/pos?ctx_err=" + quote("تعذّر تنفيذ الطلب — تحقّق من الحقول وأعد المحاولة."),
                        status_code=303,
                    )
                referer = (request.headers.get("referer") or "").strip()
                if referer and request.base_url.hostname and request.base_url.hostname in referer:
                    return RedirectResponse(referer, status_code=303)
                return RedirectResponse("/", status_code=303)
            return RedirectResponse("/auth/login?e=csrf", status_code=303)
        return JSONResponse({"detail": exc.errors()}, status_code=422)

    @app.exception_handler(HotelShiftRedirectNeeded)
    async def _hotel_shift_redirect(_request: Request, exc: HotelShiftRedirectNeeded):
        return RedirectResponse(exc.location, status_code=302)

    def _is_missing_column_error(exc: BaseException) -> bool:
        msg = str(exc).lower()
        return "no such column" in msg or "unknown column" in msg

    def _schema_error_page(request: Request, exc: Exception) -> HTMLResponse:
        detail = str(exc).strip() or type(exc).__name__
        # اقتصار الرسالة على السطر المفيد (غالباً Unknown column '…')
        for line in detail.splitlines():
            low = line.lower()
            if "unknown column" in low or "no such column" in low:
                detail = line.strip()
                break
        safe_detail = escape(detail)
        body = (
            "<!DOCTYPE html><html lang='ar' dir='rtl'><head><meta charset='utf-8'/>"
            "<title>خطأ مخطط قاعدة البيانات</title>"
            "<style>body{font-family:sans-serif;max-width:720px;margin:2rem auto;padding:1rem}"
            ".box{background:#fef2f2;border:1px solid #fecaca;border-radius:8px;padding:1rem}"
            "code{display:block;white-space:pre-wrap;background:#111;color:#eee;padding:.75rem;"
            "border-radius:6px;margin-top:.75rem;font-size:.85rem}</style></head><body>"
            "<div class='box'><h1 style='margin-top:0;font-size:1.2rem'>تعذّر إصلاح مخطط القاعدة</h1>"
            "<p>الكود أحدث من قاعدة البيانات (أو العكس). أعد تشغيل التطبيق بعد رفع آخر الملفات، "
            "أو نفّذ إصلاح المخطط يدوياً.</p>"
            f"<code>{safe_detail}</code>"
            "<p style='margin-bottom:0'><a href='/'>الرئيسية</a> · "
            "<a href='/catalog/products'>المنتجات</a></p></div></body></html>"
        )
        return HTMLResponse(body, status_code=500)

    @app.exception_handler(OperationalError)
    @app.exception_handler(ProgrammingError)
    async def _repair_schema_on_column_error(request: Request, exc: Exception):
        """إصلاح تلقائي ثم إعادة تحميل الصفحة عند نقص عمود في MySQL/SQLite."""
        if not _is_missing_column_error(exc):
            raise exc
        if request.query_params.get("_schema_repaired"):
            return _schema_error_page(request, exc)
        from infra.catalog_schema import repair_catalog_schema
        from infra.schema_bootstrap import reset_schema_patch_flag, ensure_schema_patched

        reset_schema_patch_flag()
        repair_err: Exception | None = None
        try:
            ensure_schema_patched(force=True)
            repair_catalog_schema(get_engine())
        except Exception as patch_exc:  # noqa: BLE001
            repair_err = patch_exc
            print(f"WARN schema repair failed: {patch_exc}", flush=True)
        if repair_err is not None and _is_missing_column_error(repair_err):
            return _schema_error_page(request, repair_err)
        # POST/PUT لا يُعاد كـ GET على نفس المسار (مثل /delete) وإلا يظهر Method Not Allowed.
        method = (request.method or "GET").upper()
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            referer = (request.headers.get("referer") or "").strip()
            if referer:
                if referer.startswith("/"):
                    safe_referer = referer
                else:
                    parsed = urlparse(referer)
                    if parsed.netloc in ("", request.url.netloc):
                        safe_referer = referer
                    else:
                        safe_referer = ""
                if safe_referer:
                    sep = "&" if "?" in safe_referer else "?"
                    return RedirectResponse(
                        f"{safe_referer}{sep}_schema_repaired=1",
                        status_code=303,
                    )
            path = request.url.path.rstrip("/")
            if path.endswith("/delete"):
                path = path[: -len("/delete")]
                # /admin/employees/10 → /admin/employees
                if path.rsplit("/", 1)[-1].isdigit():
                    path = path.rsplit("/", 1)[0]
            return RedirectResponse(
                f"{path or '/'}?_schema_repaired=1",
                status_code=303,
            )
        url = str(request.url.include_query_params(_schema_repaired="1"))
        return RedirectResponse(url, status_code=303)

    from app.deps import DBSession

    def _render_control_dashboard(request: Request, db, user):
        """لوحة التحكم الرئيسية (روابط سريعة + مؤشرات)."""
        from app.perf_middleware import PhaseTimer

        phases = PhaseTimer("/dashboard")

        def perm(code: str) -> bool:
            return user_has_permission(user, code)

        from modules.platform.business_domain import domain_label, resolve_finance_domain

        finance_domain = resolve_finance_domain(user, request.session)
        phases.mark("auth_domain")

        try:
            stats = collect_dashboard_stats(db, domain=finance_domain)
        except Exception as exc:
            import logging

            logging.getLogger("pos.dashboard").exception(
                "فشل تحميل إحصائيات اللوحة: %s", exc
            )
            stats = None
        phases.mark("collect_stats")

        from modules.dashboard_notify.service import badge_counts

        try:
            badges = badge_counts(db, user.id, domain=finance_domain)
        except Exception:
            badges = {}
        phases.mark("badges")

        response = templates.TemplateResponse(
            "dashboard.html",
            {
                "request": request,
                "user": user,
                "perm": perm,
                "stats": stats,
                "badge_counts": badges,
                "finance_domain_label": domain_label(finance_domain)
                if finance_domain
                else "الكل",
            },
        )
        phases.mark("template")
        phases.finish()
        return response

    @app.get("/", response_class=HTMLResponse)
    def home(
        request: Request,
        db: DBSession,
        user=Depends(get_current_user),
    ):
        if user is None:
            return RedirectResponse("/auth/login", status_code=302)

        from modules.authz.domain_scope import (
            default_landing_path,
            is_kds_only_user,
            lands_on_hotel_dashboard,
        )

        # عامل المطبخ: شاشة KDS مباشرة (لا لوحة تحكم / نقطة بيع)
        if is_kds_only_user(user):
            return RedirectResponse("/admin/kds", status_code=302)

        # موظفو الفندق: لوحة الشقق مباشرة بدل صفحة الأيقونات المكررة
        if lands_on_hotel_dashboard(user):
            from modules.authz.kiosk import requires_hotel_shift_pin

            if requires_hotel_shift_pin(user):
                return RedirectResponse("/admin/hotel/pin", status_code=302)
            return RedirectResponse(default_landing_path(user), status_code=302)

        return _render_control_dashboard(request, db, user)

    @app.get("/dashboard", response_class=HTMLResponse)
    def control_dashboard(
        request: Request,
        db: DBSession,
        user=Depends(get_current_user),
    ):
        """مسار صريح للوحة التحكم — لا يُعاد توجيهه إلى /pos."""
        if user is None:
            return RedirectResponse("/auth/login", status_code=302)
        from modules.authz.domain_scope import is_kds_only_user

        if is_kds_only_user(user):
            return RedirectResponse("/admin/kds", status_code=302)
        return _render_control_dashboard(request, db, user)

    from sqlalchemy.exc import OperationalError as _SyncOpErr
    from sqlalchemy.exc import ProgrammingError as _SyncProgErr

    @sync_api_app.exception_handler(_SyncOpErr)
    @sync_api_app.exception_handler(_SyncProgErr)
    async def _sync_api_db_error(_request: Request, _exc: Exception):
        """أخطاء DB على مسار المزامنة — JSON فقط (بدون صفحة HTML للإصلاح)."""
        return JSONResponse({"detail": "database_error"}, status_code=500)

    from app.sync_asgi import SyncApiDispatch

    return SyncApiDispatch(app, sync_api_app)


app = create_app()

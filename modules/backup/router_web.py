"""واجهة إدارة النسخ الاحتياطي والاستعادة والتصفير."""

from __future__ import annotations

import os
import secrets
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.deps import DBSession, require_any_permission, require_permission
from app.jinja_env import templates
from modules.authz.models import User
from modules.authz.permissions import BACKUP_MANAGE, CUSTOMERS_MANAGE, CUSTOMERS_VIEW
from modules.backup import service as backup_service
from modules.backup.auto_backup import (
    auto_status,
    load_oauth,
    oauth_redirect_uri,
    run_backup_now,
    save_oauth,
)
from modules.backup.drive_upload import DriveUploadError, exchange_auth_code, google_auth_url
from modules.settings.service import set_setting


router = APIRouter(prefix="/admin/backup", tags=["backup"])
_perm = require_permission(BACKUP_MANAGE)
_export_perm = require_any_permission(BACKUP_MANAGE, CUSTOMERS_VIEW)
_import_perm = require_any_permission(BACKUP_MANAGE, CUSTOMERS_MANAGE)


def _auto_page(db, request: Request) -> dict:
    status = auto_status(db)
    status["redirect_uri"] = oauth_redirect_uri(db, str(request.base_url))
    status["folder_from_env"] = bool((os.environ.get("GOOGLE_DRIVE_FOLDER_ID") or "").strip())
    return status


def _bounded_int(raw: str, default: int, low: int, high: int) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        value = default
    return min(high, max(low, value))


def _clean_client_id(raw: str) -> str:
    text = (raw or "").strip()
    if len(text) > 180:
        raise ValueError("معرّف عميل جوجل أطول من المسموح.")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
    if text and any(ch not in allowed for ch in text):
        raise ValueError("معرّف عميل جوجل يحتوي رموزاً غير مسموحة.")
    return text


def _clean_folder_id(raw: str) -> str:
    text = (raw or "").strip()
    if len(text) > 80:
        raise ValueError("معرّف مجلد درايف أطول من المسموح.")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    if text and any(ch not in allowed for ch in text):
        raise ValueError("معرّف المجلد يحتوي رموزاً غير مسموحة.")
    return text


def _backup_redirect(*, notice: str | None = None, error: str | None = None) -> RedirectResponse:
    q: dict[str, str] = {}
    if notice:
        q["notice"] = notice[:500]
    if error:
        q["error"] = str(error)[:800]
    return RedirectResponse("/admin/backup?" + urlencode(q), status_code=302)


@router.get("", response_class=HTMLResponse)
def backup_home(
    request: Request,
    db: DBSession,
    _: User = Depends(_perm),
    error: str | None = Query(None),
    notice: str | None = Query(None),
):
    backups = backup_service.list_backups()
    soft_open_preview = backup_service.preview_soft_open_day(db)
    return templates.TemplateResponse(
        "admin_backup.html",
        {
            "request": request,
            "is_sqlite": backup_service.is_sqlite(),
            "is_postgresql": backup_service.is_postgresql(),
            "is_mysql": backup_service.is_mysql(),
            "is_server_db": backup_service.is_server_database(),
            "db_kind": backup_service.db_kind_label_ar(),
            "db_path": backup_service.db_path_str(),
            "db_size": backup_service.db_size_human(),
            "backups": backups,
            "error": error,
            "notice": notice,
            "auto": _auto_page(db, request),
            "soft_open_preview": soft_open_preview,
            "soft_open_confirm_phrase": backup_service.SOFT_OPEN_CONFIRM_PHRASE,
        },
    )


@router.post("/create", response_class=HTMLResponse)
def backup_create(
    db: DBSession,
    _: User = Depends(_perm),
):
    """ينشئ نسخة احتياطية جديدة على القرص في مجلد backups/."""
    try:
        path = backup_service.make_backup()
        return _backup_redirect(notice=f"تم إنشاء النسخة: {path.name}")
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))


@router.post("/auto")
def backup_auto_save(
    db: DBSession,
    _: User = Depends(_perm),
    enabled: str = Form(""),
    hours: str = Form("24"),
    keep: str = Form("30"),
    folder: str = Form(""),
    client_id: str = Form(""),
    client_secret: str = Form(""),
):
    """يحفظ موعد النسخ وبيانات ربط درايف. السر يُحفظ في ملف محلي خارج الإعدادات."""
    try:
        folder_clean = _clean_folder_id(folder)
        client_clean = _clean_client_id(client_id)
    except ValueError as exc:
        return _backup_redirect(error=str(exc))
    secret = (client_secret or "").strip()
    if len(secret) > 400:
        return _backup_redirect(error="سر عميل جوجل أطول من المسموح.")
    set_setting(db, "backup_auto_enabled", "1" if enabled.strip() in ("1", "on", "true") else "0")
    set_setting(db, "backup_auto_hours", str(_bounded_int(hours, 24, 1, 168)))
    set_setting(db, "backup_keep_count", str(_bounded_int(keep, 30, 1, 90)))
    if not (os.environ.get("GOOGLE_DRIVE_FOLDER_ID") or "").strip():
        set_setting(db, "backup_drive_folder_id", folder_clean)
    stored = load_oauth()
    if client_clean:
        stored["client_id"] = client_clean
    if secret:
        stored["client_secret"] = secret
    if client_clean or secret:
        save_oauth(stored)
    db.commit()
    return _backup_redirect(notice="حُفظت إعدادات النسخ التلقائي.")


@router.post("/drive/start")
def backup_drive_start(
    request: Request,
    db: DBSession,
    _: User = Depends(_perm),
):
    from modules.backup.auto_backup import drive_secrets

    secrets_now = drive_secrets()
    if not secrets_now["client_id"] or not secrets_now["client_secret"]:
        return _backup_redirect(error="احفظ معرّف عميل جوجل وسرّه قبل الربط.")
    state = secrets.token_urlsafe(24)
    request.session["drive_oauth_state"] = state
    target = google_auth_url(
        client_id=secrets_now["client_id"],
        redirect_uri=oauth_redirect_uri(db, str(request.base_url)),
        state=state,
    )
    return RedirectResponse(target, status_code=302)


@router.get("/drive/callback")
def backup_drive_callback(
    request: Request,
    db: DBSession,
    _: User = Depends(_perm),
    code: str = Query(""),
    state: str = Query(""),
    error: str = Query(""),
):
    from modules.backup.auto_backup import drive_secrets

    expected = str(request.session.pop("drive_oauth_state", "") or "")
    if error:
        return _backup_redirect(error="أُلغي ربط جوجل درايف.")
    if not expected or state != expected:
        return _backup_redirect(error="انتهت جلسة الربط. اضغط ربط جوجل درايف من جديد.")
    secrets_now = drive_secrets()
    try:
        token = exchange_auth_code(
            client_id=secrets_now["client_id"],
            client_secret=secrets_now["client_secret"],
            code=code,
            redirect_uri=oauth_redirect_uri(db, str(request.base_url)),
        )
    except (DriveUploadError, ValueError) as exc:
        return _backup_redirect(error=str(exc))
    stored = load_oauth()
    stored["refresh_token"] = token
    if secrets_now["client_id"] and not stored.get("client_id"):
        stored["client_id"] = secrets_now["client_id"]
    if secrets_now["client_secret"] and not stored.get("client_secret"):
        if not (os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET") or "").strip():
            stored["client_secret"] = secrets_now["client_secret"]
    save_oauth(stored)
    return _backup_redirect(notice="تم ربط جوجل درايف. النسخة القادمة ستُرفع إلى المجلد.")


@router.post("/auto/run")
def backup_auto_run(
    db: DBSession,
    _: User = Depends(_perm),
):
    note = run_backup_now(db)
    db.commit()
    if note.startswith("فشل"):
        return _backup_redirect(error=note)
    return _backup_redirect(notice=note)


@router.get("/download/current")
def backup_download_current(_: User = Depends(_perm)):
    """ينزّل نسخة من القاعدة الحالية مباشرة."""
    try:
        tmp_dir = Path(tempfile.gettempdir()) / "pos-backup-tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        path = backup_service.make_backup(tmp_dir)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        ext = path.suffix or backup_service.backup_file_suffix()
        return FileResponse(
            str(path),
            filename=f"pos-backup-{ts}{ext}",
            media_type="application/octet-stream",
        )
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))


@router.get("/download/{name}")
def backup_download_named(name: str, _: User = Depends(_perm)):
    """ينزّل نسخة احتياطية موجودة بالاسم."""
    p = backup_service.backup_path_for(name)
    if p is None:
        return _backup_redirect(error="النسخة غير موجودة أو الاسم غير صالح.")
    return FileResponse(
        str(p),
        filename=p.name,
        media_type="application/octet-stream",
    )


@router.post("/delete/{name}")
def backup_delete_named(name: str, _: User = Depends(_perm)):
    p = backup_service.backup_path_for(name)
    if p is None:
        return _backup_redirect(error="النسخة غير موجودة.")
    try:
        p.unlink()
        return _backup_redirect(notice=f"تم حذف {name}")
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))


@router.post("/delete-bulk")
@router.get("/delete-bulk")
async def backup_delete_bulk(
    request: Request,
    _: User = Depends(_perm),
):
    """حذف عدة نسخ احتياطية دفعة واحدة."""
    if request.method.upper() == "GET":
        return _backup_redirect(error="استخدم زر «حذف المحدد» من صفحة النسخ الاحتياطي.")
    form = await request.form()
    raw_names = form.getlist("names") if hasattr(form, "getlist") else []
    names = [str(n).strip() for n in raw_names if str(n or "").strip()]
    # دعم حقل واحد مفصول بفواصل إن لزم
    if not names:
        single = str(form.get("names") or "").strip()
        if single:
            names = [x.strip() for x in single.split(",") if x.strip()]
    if not names:
        return _backup_redirect(error="لم تُحدَّد أي نسخة للحذف.")

    deleted: list[str] = []
    missing: list[str] = []
    errors: list[str] = []
    for name in names:
        p = backup_service.backup_path_for(name)
        if p is None:
            missing.append(name)
            continue
        try:
            p.unlink()
            deleted.append(name)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")

    if deleted and not missing and not errors:
        return _backup_redirect(notice=f"تم حذف {len(deleted)} نسخة احتياطية.")
    parts: list[str] = []
    if deleted:
        parts.append(f"حُذف {len(deleted)}")
    if missing:
        parts.append(f"غير موجود: {len(missing)}")
    if errors:
        parts.append("أخطاء: " + "؛ ".join(errors[:3]))
    if deleted:
        return _backup_redirect(notice=" — ".join(parts))
    return _backup_redirect(error=" — ".join(parts) or "تعذّر الحذف.")


@router.post("/restore-uploaded", response_class=HTMLResponse)
async def backup_restore_uploaded(
    file: UploadFile = File(...),
    _: User = Depends(_perm),
):
    """يستعيد قاعدة البيانات من ملف يرفعه المستخدم. يأخذ نسخة أمان أولاً."""
    name = Path(file.filename or "").name.lower()
    expected = backup_service.backup_file_suffix()
    allowed = name.endswith(expected) or (
        expected == ".sql" and (name.endswith(".sql.gz") or name.endswith(".gz"))
    )
    if not allowed:
        return _backup_redirect(error=f"ارفع ملف {expected} أو {expected}.gz فقط.")
    tmp_suffix = ".sql.gz" if name.endswith(".gz") else (expected or ".bak")
    fd, tmp_path = tempfile.mkstemp(suffix=tmp_suffix)
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(file.file, out)
        tmp = Path(tmp_path)
        if tmp.stat().st_size < 32:
            return _backup_redirect(
                error=(
                    "الملف فارغ أو قُطع أثناء الرفع. على السيرفر زد "
                    "client_max_body_size في nginx إلى 256M (الملفات الحالية ~90MB)."
                )
            )
        safety = backup_service.restore_backup(tmp)
        return _backup_redirect(
            notice=f"تمت الاستعادة. نسخة الأمان قبل الاستعادة: {safety.name}"
        )
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


@router.post("/restore-existing/{name}", response_class=HTMLResponse)
def backup_restore_existing(name: str, _: User = Depends(_perm)):
    p = backup_service.backup_path_for(name)
    if p is None:
        return _backup_redirect(error="النسخة غير موجودة.")
    try:
        safety = backup_service.restore_backup(p)
        return _backup_redirect(notice=f"تمت استعادة {name}. نسخة الأمان: {safety.name}")
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))


@router.post("/reset/transactions", response_class=HTMLResponse)
def reset_transactions(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """تصفير الحركات فقط — الاحتفاظ بالكتالوج والمستخدمين والإعدادات والأصول."""
    if confirm.strip() != "محو الحركات":
        return _backup_redirect(error="يجب كتابة عبارة التأكيد بالضبط: محو الحركات")
    # نسخة احتياطية أمان أولاً
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.clear_transactions(db, keep_fixed_assets=True)
    return _backup_redirect(notice=f"تم تصفير الحركات. صفوف محذوفة: {sum(counts.values())}")


@router.post("/reset/all-except-users", response_class=HTMLResponse)
def reset_all_except_users(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """تصفير كل البيانات عدا المستخدمين والصلاحيات."""
    if confirm.strip() != "محو كل البيانات":
        return _backup_redirect(error="يجب كتابة عبارة التأكيد بالضبط: محو كل البيانات")
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.clear_all_except_users(db)
    return _backup_redirect(
        notice=f"تم تصفير كل البيانات عدا المستخدمين. صفوف محذوفة: {sum(counts.values())}"
    )


@router.get("/export-customers")
def backup_export_customers(
    request: Request,
    db: DBSession,
    user: User = Depends(_export_perm),
):
    """تصدير العملاء (نقاط + إحالة) — مسار مستقل لا يتعارض مع /admin/customers/{id}."""
    from modules.customers.export import export_customers_for_request

    return export_customers_for_request(request, db, user)


@router.post("/import-customers")
async def backup_import_customers(
    db: DBSession,
    user: User = Depends(_import_perm),
    file: UploadFile = File(...),
    update_existing: str = Form("on"),
    create_missing: str = Form("on"),
    restore_points: str = Form("on"),
    restore_wallet: str = Form("on"),
    restore_referral: str = Form("on"),
):
    from modules.customers.import_handlers import handle_customers_import

    return await handle_customers_import(
        db,
        user,
        file=file,
        update_existing=update_existing,
        create_missing=create_missing,
        restore_points=restore_points,
        restore_wallet=restore_wallet,
        restore_referral=restore_referral,
        return_to="/admin/backup",
    )


@router.post("/clear-notifications", response_class=HTMLResponse)
def clear_notifications_route(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """تصفير عداد الجرس ومركز الإشعارات دون مسح العملاء أو الحركات."""
    if confirm.strip() != "تصفير الإشعارات":
        return _backup_redirect(
            error="يجب كتابة عبارة التأكيد بالضبط: تصفير الإشعارات"
        )
    counts = backup_service.clear_notifications(db)
    return _backup_redirect(
        notice=f"تم تصفير الإشعارات. صفوف محذوفة: {sum(counts.values())}"
    )


@router.post("/clear-settlements", response_class=HTMLResponse)
def clear_settlements_route(
    db: DBSession,
    user: User = Depends(_perm),
    confirm: str = Form(""),
    restore_inventory: str = Form(""),
):
    """تصفير قائمة تسوية وجبات الشقق — دون مسح الحجوزات أو العملاء."""
    if confirm.strip() != "تصفير التسوية":
        return _backup_redirect(
            error="يجب كتابة عبارة التأكيد بالضبط: تصفير التسوية"
        )
    do_restore = (restore_inventory or "").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
        "نعم",
    )
    # لا نُنشئ mysqldump هنا — على الإنتاج يعلّق الطلب دقائق قبل بدء التصفير.
    # التصفير نفسه سريع (تحديث جماعي) ما لم يُفعَّل إرجاع المخزون.
    counts = backup_service.clear_room_settlements(
        db,
        user_id=getattr(user, "id", None),
        restore_inventory=do_restore,
    )
    inv_lbl = "مع إرجاع المخزون" if do_restore else "بدون إرجاع المخزون"
    notice = (
        f"تم تصفير التسوية ({inv_lbl}). "
        f"مفتوحة قبل: {counts.get('open_before', 0)} — "
        f"ملغاة: {counts.get('voided', 0)} — "
        f"أُغلقت (مدفوعة): {counts.get('closed_paid', 0)} — "
        f"تخطّي: {counts.get('skipped', 0)}"
    )
    first_err = counts.get("first_error")
    if first_err:
        notice += f" — أول خطأ: {first_err}"
    return _backup_redirect(notice=notice)


@router.post("/clear-inventory", response_class=HTMLResponse)
def clear_inventory_route(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """مستوى مطعم ١: تصفير أرصدة المخزون فقط."""
    if confirm.strip() != "تصفير المخزون":
        return _backup_redirect(
            error="يجب كتابة عبارة التأكيد بالضبط: تصفير المخزون"
        )
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.clear_inventory_balances(db)
    return _backup_redirect(
        notice=(
            "تم تصفير المخزون (مستوى ١). "
            f"أرصدة: {counts.get('stock_balances_zeroed', 0)} — "
            f"أصناف: {counts.get('products_stock_zeroed', 0)} — "
            f"دفعات: {counts.get('inventory_lots_zeroed', 0)} — "
            f"حركات محذوفة: {counts.get('stock_movements', 0)}"
        )
    )


@router.post("/clear-inventory-purchases", response_class=HTMLResponse)
def clear_inventory_purchases_route(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """مستوى مطعم ٢: مخزون + فواتير الشراء/المصروف."""
    if confirm.strip() != "تصفير المخزون والمشتريات":
        return _backup_redirect(
            error="يجب كتابة عبارة التأكيد بالضبط: تصفير المخزون والمشتريات"
        )
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.clear_inventory_and_purchases(db)
    return _backup_redirect(
        notice=(
            "تم تصفير المخزون والمشتريات (مستوى ٢). "
            f"مشتريات: {counts.get('purchases', 0)} — "
            f"بنود: {counts.get('purchase_lines', 0)} — "
            f"مدفوعات: {counts.get('purchase_payments', 0)} — "
            f"أرصدة: {counts.get('stock_balances_zeroed', 0)}"
        )
    )


@router.post("/clear-restaurant-ops", response_class=HTMLResponse)
def clear_restaurant_ops_route(
    db: DBSession,
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """مستوى مطعم ٣: مخزون + مشتريات + مبيعات + جلسات الكاشير."""
    if confirm.strip() != "تصفير المطعم":
        return _backup_redirect(
            error="يجب كتابة عبارة التأكيد بالضبط: تصفير المطعم"
        )
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.clear_restaurant_sales_purchases_inventory(db)
    return _backup_redirect(
        notice=(
            "تم تصفير عمليات المطعم (مستوى ٣). "
            f"مبيعات: {counts.get('sales', 0)} — "
            f"جلسات: {counts.get('pos_shifts', 0)} — "
            f"مشتريات: {counts.get('purchases', 0)} — "
            f"أرصدة صفر: {counts.get('stock_balances_zeroed', 0)}. "
            "حجوزات الفندق لم تُمسح."
        )
    )


@router.post("/soft-open-day", response_class=HTMLResponse)
def soft_open_day_route(
    db: DBSession,
    user: User = Depends(_perm),
    confirm: str = Form(""),
    include_settlements: str = Form("1"),
    restore_inventory: str = Form(""),
):
    """افتتاح كيوم جديد: مستوى ٣ + تصفير تسوية وجبات الشقق (أداة فقط — لا تُنفَّذ تلقائياً)."""
    phrase = backup_service.SOFT_OPEN_CONFIRM_PHRASE
    if confirm.strip() != phrase:
        return _backup_redirect(
            error=f"يجب كتابة عبارة التأكيد بالضبط: {phrase}"
        )
    do_settlements = (include_settlements or "").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
        "نعم",
    )
    do_restore = (restore_inventory or "").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
        "نعم",
    )
    try:
        backup_service.make_backup()
    except Exception:
        pass
    counts = backup_service.soft_open_as_new_day(
        db,
        user_id=getattr(user, "id", None),
        include_restaurant_ops=True,
        include_room_settlements=do_settlements,
        restore_settlement_inventory=do_restore,
    )
    notice = (
        "تم افتتاح المطعم كيوم جديد. "
        f"مبيعات: {counts.get('sales', 0)} — "
        f"جلسات: {counts.get('pos_shifts', 0)} — "
        f"مشتريات: {counts.get('purchases', 0)} — "
        f"أرصدة صفر: {counts.get('stock_balances_zeroed', 0)}"
    )
    if do_settlements:
        notice += (
            f" — تسوية مفتوحة قبل: {counts.get('settlement_open_before', 0)}"
            f" / ملغاة: {counts.get('settlement_voided', 0)}"
        )
        first_err = counts.get("settlement_first_error")
        if first_err:
            notice += f" — تحذير تسوية: {first_err}"
    notice += ". حجوزات الفندق والأصناف والعملاء لم تُمسح."
    return _backup_redirect(notice=notice)


@router.post("/reset/factory", response_class=HTMLResponse)
def reset_factory(
    _: User = Depends(_perm),
    confirm: str = Form(""),
):
    """التصفير الكامل (مصنع) — SQLite: حذف الملف. PostgreSQL: غير متاح."""
    if not backup_service.is_sqlite():
        return _backup_redirect(
            error="التصفير الكامل (مصنع) متاح لـ SQLite فقط. على MySQL/PostgreSQL أنشئ قاعدة جديدة يدوياً."
        )
    if confirm.strip() != "تصفير المصنع الكامل":
        return _backup_redirect(error="يجب كتابة عبارة التأكيد بالضبط: تصفير المصنع الكامل")
    try:
        result = backup_service.factory_reset()
        msg = (
            f"تم التصفير الكامل. أُرشفت القاعدة القديمة في: {Path(result['archived_to']).name}. "
            "يُستحسن إعادة تشغيل الخادم لإعادة بذر بيانات افتراضية."
        )
        return _backup_redirect(notice=msg)
    except Exception as e:  # noqa: BLE001
        return _backup_redirect(error=str(e))

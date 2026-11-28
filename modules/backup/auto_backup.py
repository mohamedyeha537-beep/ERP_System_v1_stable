"""نسخ احتياطي تلقائي على القرص ثم رفعه إلى جوجل درايف إن كان مربوطاً."""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from modules.backup.drive_upload import DriveUploadError, upload_backup_file
from modules.backup.service import _backup_dir, list_backups, make_backup
from modules.settings.service import get_int, get_public_base_url, get_setting, set_setting

log = logging.getLogger("pos.backup")

MIN_FREE_BYTES = 400 * 1024 * 1024


def _disk_has_room(directory: Path) -> bool:
    try:
        return shutil.disk_usage(directory).free >= MIN_FREE_BYTES
    except OSError:
        return True


OAUTH_FILE_NAME = ".google_drive_oauth.json"
KEEP_ALWAYS = frozenset({"pos-backup-20261020-083611.sql"})


def oauth_file_path() -> Path:
    return _backup_dir() / OAUTH_FILE_NAME


def load_oauth() -> dict:
    path = oauth_file_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_oauth(data: dict) -> None:
    path = oauth_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def drive_secrets() -> dict[str, str]:
    """البيئة تتقدم على الملف حتى لا يُطبع السر في الصفحة."""
    stored = load_oauth()
    return {
        "client_id": (os.environ.get("GOOGLE_DRIVE_CLIENT_ID") or stored.get("client_id") or "").strip(),
        "client_secret": (
            os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET") or stored.get("client_secret") or ""
        ).strip(),
        "refresh_token": (
            os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN") or stored.get("refresh_token") or ""
        ).strip(),
    }


def folder_id(db: Session) -> str:
    env = (os.environ.get("GOOGLE_DRIVE_FOLDER_ID") or "").strip()
    if env:
        return env
    return (get_setting(db, "backup_drive_folder_id", "") or "").strip()


def oauth_redirect_uri(db: Session, request_base: str) -> str:
    base = get_public_base_url(db) or (request_base or "").rstrip("/")
    return f"{base}/admin/backup/drive/callback"


def drive_is_ready(db: Session) -> bool:
    secrets = drive_secrets()
    return bool(secrets["client_id"] and secrets["client_secret"] and secrets["refresh_token"] and folder_id(db))


def backup_is_due(
    last_at: datetime | None,
    now: datetime,
    interval_hours: int,
) -> bool:
    hours = max(1, int(interval_hours or 24))
    if last_at is None:
        return True
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    return now - last_at >= timedelta(hours=hours)


def parse_last_ok(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def prune_local_backups(directory: Path, keep: int) -> list[str]:
    """يبقي أحدث النسخ فقط. لا يمس ملف ربط درايف."""
    keep_n = max(1, int(keep or 1))
    files = [
        p
        for p in directory.glob("pos-backup-*")
        if p.is_file() and not p.name.endswith(".sig")
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed: list[str] = []
    for path in files[keep_n:]:
        if path.name in KEEP_ALWAYS:
            continue
        path.unlink(missing_ok=True)
        sig = path.parent / f"{path.name}.sig"
        sig.unlink(missing_ok=True)
        removed.append(path.name)
    return removed


def run_if_due(db: Session, *, now: datetime | None = None, opener=None) -> str | None:
    """ينشئ نسخة إن حان موعدها. يعيد رسالة الحالة أو None إن لم يحن الموعد."""
    enabled = (get_setting(db, "backup_auto_enabled", "1") or "1").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    moment = now or datetime.now(timezone.utc)
    hours = max(1, get_int(db, "backup_auto_hours", 24))
    last_ok = parse_last_ok(get_setting(db, "backup_last_ok_at", ""))
    last_try = parse_last_ok(get_setting(db, "backup_last_attempt_at", ""))
    last = last_ok
    if last_try is not None and (last is None or last_try > last):
        last = last_try
    if not backup_is_due(last, moment, hours):
        return None
    set_setting(db, "backup_last_attempt_at", moment.isoformat())
    db.commit()
    return run_backup_now(db, opener=opener)


def run_backup_now(db: Session, *, opener=None) -> str:
    target = _backup_dir()
    if not _disk_has_room(target):
        message = "القرص ممتلئ. حرّر 400 ميغابايت على الأقل ثم أعد النسخ. لم تُحذف النسخ القديمة."
        set_setting(db, "backup_last_error", message[:240])
        log.error(message)
        return "فشل إنشاء النسخة: " + message
    try:
        path = make_backup()
    except Exception as exc:
        message = f"فشل إنشاء النسخة: {exc}"
        set_setting(db, "backup_last_error", message[:240])
        log.exception("auto backup create failed")
        return message
    drive_note = _upload_if_ready(db, path, opener=opener)
    raw_keep = (get_setting(db, "backup_keep_count", "") or "").strip()
    if raw_keep:
        prune_local_backups(path.parent, max(1, get_int(db, "backup_keep_count", 30)))
    set_setting(db, "backup_last_ok_at", datetime.now(timezone.utc).isoformat())
    set_setting(db, "backup_last_name", path.name)
    summary = f"تم حفظ {path.name} على القرص. {drive_note}"
    set_setting(db, "backup_last_error", "" if drive_note.startswith("رُفعت") else drive_note[:240])
    log.info(summary)
    return summary


def _upload_if_ready(db: Session, path: Path, *, opener=None) -> str:
    if not drive_is_ready(db):
        return "جوجل درايف غير مربوط، النسخة على القرص فقط."
    secrets = drive_secrets()
    try:
        file_id = upload_backup_file(
            path=path,
            client_id=secrets["client_id"],
            client_secret=secrets["client_secret"],
            refresh_token=secrets["refresh_token"],
            folder_id=folder_id(db),
            opener=opener,
        )
    except (DriveUploadError, OSError, json.JSONDecodeError) as exc:
        log.exception("google drive upload failed for %s", path.name)
        return f"النسخة على القرص، وفشل رفعها إلى درايف: {exc}"
    set_setting(db, "backup_last_drive_file", file_id[:80])
    return f"رُفعت إلى جوجل درايف ({file_id})."


def auto_status(db: Session) -> dict:
    backups = list_backups()
    secrets = drive_secrets()
    return {
        "enabled": (get_setting(db, "backup_auto_enabled", "1") or "1") not in ("0", "false", "no", "off"),
        "hours": max(1, get_int(db, "backup_auto_hours", 24)),
        "keep": max(1, get_int(db, "backup_keep_count", 30)),
        "last_ok": get_setting(db, "backup_last_ok_at", ""),
        "last_name": get_setting(db, "backup_last_name", ""),
        "last_error": get_setting(db, "backup_last_error", ""),
        "folder_id": folder_id(db),
        "client_saved": bool(secrets["client_id"] and secrets["client_secret"]),
        "connected": drive_is_ready(db),
        "local_count": len(backups),
    }

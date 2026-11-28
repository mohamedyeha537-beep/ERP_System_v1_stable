"""رفع ملف صوت تنبيه KDS من الأدمن."""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.orm import Session

from modules.settings.service import get_setting, set_setting

KEY_KDS_SOUND_CUSTOM_FILE = "pos_kds_sound_custom_file"

_ALLOWED_EXT = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".webm"}
_MAX_BYTES = 3 * 1024 * 1024  # 3 MB


def kds_sounds_dir() -> Path:
    root = Path(__file__).resolve().parents[2] / "app" / "static" / "uploads" / "kds_sounds"
    root.mkdir(parents=True, exist_ok=True)
    return root


def custom_sound_filename(db: Session) -> str:
    return (get_setting(db, KEY_KDS_SOUND_CUSTOM_FILE, "") or "").strip()


def custom_sound_url(db: Session) -> str | None:
    name = custom_sound_filename(db)
    if not name:
        return None
    safe = Path(name).name
    if safe != name or ".." in name:
        return None
    fp = kds_sounds_dir() / safe
    if not fp.is_file():
        return None
    return f"/uploads/kds_sounds/{safe}"


def clear_custom_sound(db: Session) -> None:
    name = custom_sound_filename(db)
    if name:
        fp = kds_sounds_dir() / Path(name).name
        if fp.is_file():
            try:
                fp.unlink()
            except OSError:
                pass
    set_setting(db, KEY_KDS_SOUND_CUSTOM_FILE, "")


def save_custom_sound(db: Session, upload: UploadFile) -> str:
    """يحفظ الملف ويعيد اسمه. يرفع ValueError عند الرفض."""
    raw_name = (upload.filename or "").strip()
    if not raw_name:
        raise ValueError("اختر ملف صوت أولاً.")
    ext = Path(raw_name).suffix.lower()
    if ext not in _ALLOWED_EXT:
        raise ValueError(
            "صيغة غير مدعومة. استخدم: mp3 / wav / ogg / m4a / aac / webm"
        )
    data = upload.file.read(_MAX_BYTES + 1)
    if not data:
        raise ValueError("الملف فارغ.")
    if len(data) > _MAX_BYTES:
        raise ValueError("حجم الملف أكبر من 3 ميغابايت.")

    # استبدال الملف السابق إن وُجد
    old = custom_sound_filename(db)
    if old:
        old_fp = kds_sounds_dir() / Path(old).name
        if old_fp.is_file():
            try:
                old_fp.unlink()
            except OSError:
                pass

    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", Path(raw_name).stem)[:40].strip("-") or "alert"
    fname = f"{stem}-{uuid.uuid4().hex[:8]}{ext}"
    dest = kds_sounds_dir() / fname
    dest.write_bytes(data)
    set_setting(db, KEY_KDS_SOUND_CUSTOM_FILE, fname)
    return fname

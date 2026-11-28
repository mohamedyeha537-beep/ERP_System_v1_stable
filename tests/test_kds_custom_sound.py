"""رفع واختيار ملف صوت KDS المخصص."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import UploadFile

from modules.kds import sound_upload
from modules.sales.order_policy import _normalize_sound_profile


def test_normalize_includes_custom_profile():
    assert _normalize_sound_profile("custom") == "custom"
    assert _normalize_sound_profile("unknown") == "beep"


def test_save_and_resolve_custom_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(sound_upload, "kds_sounds_dir", lambda: tmp_path)
    store: dict[str, str] = {}

    def fake_get(_db, key, default=""):
        return store.get(key, default)

    def fake_set(_db, key, value):
        store[key] = value

    monkeypatch.setattr(sound_upload, "get_setting", fake_get)
    monkeypatch.setattr(sound_upload, "set_setting", fake_set)

    upload = UploadFile(filename="kitchen-alert.mp3", file=BytesIO(b"ID3fakeaudio"))
    name = sound_upload.save_custom_sound(MagicMock(), upload)
    assert name.endswith(".mp3")
    assert (tmp_path / name).is_file()
    assert sound_upload.custom_sound_url(MagicMock()) == f"/uploads/kds_sounds/{name}"

    sound_upload.clear_custom_sound(MagicMock())
    assert store.get(sound_upload.KEY_KDS_SOUND_CUSTOM_FILE, "") == ""
    assert not (tmp_path / name).exists()
    assert sound_upload.custom_sound_url(MagicMock()) is None


def test_reject_bad_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(sound_upload, "kds_sounds_dir", lambda: tmp_path)
    monkeypatch.setattr(sound_upload, "get_setting", lambda *_a, **_k: "")
    monkeypatch.setattr(sound_upload, "set_setting", lambda *_a, **_k: None)
    upload = UploadFile(filename="x.exe", file=BytesIO(b"MZ"))
    with pytest.raises(ValueError, match="صيغة"):
        sound_upload.save_custom_sound(MagicMock(), upload)


def test_admin_settings_form_has_upload_field():
    html = Path("app/templates/admin_settings.html").read_text(encoding="utf-8")
    assert 'enctype="multipart/form-data"' in html
    assert 'name="kds_sound_file"' in html
    assert "ملف صوتي مرفوع" in html or "custom" in html

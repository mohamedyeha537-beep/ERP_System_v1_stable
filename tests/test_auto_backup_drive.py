"""موعد النسخ التلقائي وحذف القديم ورسالة درايف."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from modules.backup.auto_backup import backup_is_due, prune_local_backups
from modules.backup.drive_upload import (
    access_token_from_refresh,
    google_auth_url,
    start_resumable_upload,
)


def test_auth_url_requests_existing_drive_folder():
    url = google_auth_url(
        client_id="cid",
        redirect_uri="https://pos.baytak.ly/admin/backup/drive/callback",
        state="abc",
    )
    assert "accounts.google.com" in url
    assert "state=abc" in url
    assert "auth%2Fdrive" in url
    assert "drive.file" not in url


def test_first_backup_is_due_when_never_run():
    now = datetime(2026, 10, 26, tzinfo=timezone.utc)
    assert backup_is_due(None, now, 24) is True


def test_backup_waits_until_interval():
    now = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
    last = now - timedelta(hours=10)
    assert backup_is_due(last, now, 24) is False
    assert backup_is_due(last, now, 6) is True


def test_prune_keeps_newest_and_signature(tmp_path: Path):
    older = tmp_path / "pos-backup-20261001.sql"
    newer = tmp_path / "pos-backup-20261002.sql"
    older.write_text("old", encoding="utf-8")
    newer.write_text("new", encoding="utf-8")
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_700_000_100, 1_700_000_100))
    sig = tmp_path / "pos-backup-20261001.sql.sig"
    sig.write_text("sig", encoding="utf-8")
    secret = tmp_path / ".google_drive_oauth.json"
    secret.write_text("{}", encoding="utf-8")
    safety = tmp_path / "pos-backup-20261020-083611.sql"
    safety.write_text("safety", encoding="utf-8")
    os.utime(safety, (1_600_000_000, 1_600_000_000))
    removed = prune_local_backups(tmp_path, keep=1)
    assert removed == ["pos-backup-20261001.sql"]
    assert newer.is_file()
    assert safety.is_file()
    assert not older.exists()
    assert not sig.exists()
    assert secret.is_file()


class _FakeResponse:
    def __init__(self, body: bytes, headers: dict):
        self._body = body
        self.headers = headers
        self.status = 200

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_refresh_then_resumable_location():
    calls = []

    def opener(request, timeout=120):
        calls.append(request.full_url)
        if "oauth2.googleapis.com" in request.full_url:
            return _FakeResponse(b'{"access_token":"ya29.test"}', {})
        return _FakeResponse(b"", {"Location": "https://upload.example/session"})

    token = access_token_from_refresh(
        client_id="id",
        client_secret="secret",
        refresh_token="refresh",
        opener=opener,
    )
    assert token == "ya29.test"
    location = start_resumable_upload(
        access_token=token,
        folder_id="folder-1",
        file_name="pos-backup-1.sql",
        size=12,
        opener=opener,
    )
    assert location == "https://upload.example/session"
    assert len(calls) == 2

"""رفع نسخة احتياطية إلى جوجل درايف عبر رمز التحديث (OAuth)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_START = (
    "https://www.googleapis.com/upload/drive/v3/files"
    "?uploadType=resumable&fields=id&supportsAllDrives=true"
)
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


class DriveUploadError(RuntimeError):
    pass


def google_auth_url(*, client_id: str, redirect_uri: str, state: str) -> str:
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": DRIVE_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return f"{AUTH_URL}?{query}"


def _read_http(opener, request: Request, timeout: int = 120) -> tuple[int, dict, bytes]:
    open_fn = opener or urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            headers = {k.lower(): v for k, v in response.headers.items()}
            body = response.read()
            return status, headers, body
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise DriveUploadError(f"جوجل درايف رفض الطلب ({exc.code}): {detail}") from exc


def exchange_auth_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    opener=None,
) -> str:
    """يبادل رمز الموافقة برمز تحديث يُحفظ للرفع التلقائي."""
    payload = urlencode(
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode()
    request = Request(TOKEN_URL, data=payload, method="POST")
    _status, _headers, body = _read_http(opener, request)
    data = json.loads(body.decode("utf-8"))
    token = (data.get("refresh_token") or "").strip()
    if not token:
        raise DriveUploadError(
            "جوجل لم يُرجع رمز تحديث. أعد الربط ووافق على الصلاحية من جديد."
        )
    return token


def access_token_from_refresh(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    opener=None,
) -> str:
    payload = urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode()
    request = Request(TOKEN_URL, data=payload, method="POST")
    _status, _headers, body = _read_http(opener, request)
    data = json.loads(body.decode("utf-8"))
    token = (data.get("access_token") or "").strip()
    if not token:
        raise DriveUploadError("تعذّر تجديد الدخول إلى جوجل درايف. أعد ربط الحساب.")
    return token


def start_resumable_upload(
    *,
    access_token: str,
    folder_id: str,
    file_name: str,
    size: int,
    opener=None,
) -> str:
    meta = {"name": file_name}
    folder = (folder_id or "").strip()
    if folder:
        meta["parents"] = [folder]
    raw = json.dumps(meta).encode("utf-8")
    request = Request(
        UPLOAD_START,
        data=raw,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "application/octet-stream",
            "X-Upload-Content-Length": str(int(size)),
        },
    )
    _status, headers, _body = _read_http(opener, request)
    location = (headers.get("location") or "").strip()
    if not location:
        raise DriveUploadError("جوجل درايف لم يُرجع رابط الرفع.")
    return location


def put_upload(*, upload_url: str, path: Path, opener=None) -> str:
    data = Path(path).read_bytes()
    request = Request(
        upload_url,
        data=data,
        method="PUT",
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(data)),
        },
    )
    _status, _headers, body = _read_http(opener, request, timeout=600)
    parsed = json.loads(body.decode("utf-8") or "{}")
    file_id = (parsed.get("id") or "").strip()
    if not file_id:
        raise DriveUploadError("اكتمل الرفع لكن جوجل لم يُرجع رقم الملف.")
    return file_id


def upload_backup_file(
    *,
    path: Path,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    folder_id: str,
    opener=None,
) -> str:
    token = access_token_from_refresh(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        opener=opener,
    )
    size = Path(path).stat().st_size
    location = start_resumable_upload(
        access_token=token,
        folder_id=folder_id,
        file_name=Path(path).name,
        size=size,
        opener=opener,
    )
    return put_upload(upload_url=location, path=path, opener=opener)

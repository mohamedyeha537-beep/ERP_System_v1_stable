from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import UploadFile

_ALLOWED = {".jpg", ".jpeg", ".png", ".webp"}
_MAX = 2 * 1024 * 1024
_UPLOAD_DIR = Path("hotel") / "rooms"


def room_image_public_url(image_filename: str | None) -> str | None:
    raw = (image_filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    return f"/uploads/hotel/rooms/{raw}"


def save_room_image(upload: UploadFile, static_root: Path) -> str:
    if not upload or not upload.filename:
        raise ValueError("لم تُرفع صورة.")
    ext = Path(upload.filename).suffix.lower()
    if ext not in _ALLOWED:
        raise ValueError("صيغة الصورة غير مدعومة (jpg, png, webp).")
    data = upload.file.read()
    if len(data) > _MAX:
        raise ValueError("حجم الصورة أكبر من 2 ميغابايت.")
    dest_dir = static_root / "uploads" / _UPLOAD_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/rooms/{fname}"


_MEDIA_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
_MEDIA_VIDEO_EXT = {".mp4", ".webm"}
_MEDIA_IMAGE_MAX = 3 * 1024 * 1024
_MEDIA_VIDEO_MAX = 25 * 1024 * 1024
_MEDIA_DIR = Path("hotel") / "room_media"


def room_media_public_url(filename: str | None) -> str | None:
    raw = (filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    return f"/uploads/hotel/room_media/{raw}"


def save_room_media(upload: UploadFile, static_root: Path, *, kind: str) -> str:
    if not upload or not upload.filename:
        raise ValueError("لم يُرفع ملف.")
    ext = Path(upload.filename).suffix.lower()
    is_video = kind.upper() == "VIDEO"
    allowed = _MEDIA_VIDEO_EXT if is_video else _MEDIA_IMAGE_EXT
    max_bytes = _MEDIA_VIDEO_MAX if is_video else _MEDIA_IMAGE_MAX
    if ext not in allowed:
        raise ValueError("صيغة الملف غير مدعومة.")
    data = upload.file.read()
    if len(data) > max_bytes:
        raise ValueError("حجم الملف كبير جداً.")
    dest_dir = static_root / "uploads" / _MEDIA_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/room_media/{fname}"


_GUEST_DOC_EXT = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
_GUEST_DOC_MAX = 3 * 1024 * 1024
_GUEST_DOC_DIR = Path("hotel") / "guest_documents"


def guest_id_document_public_url(filename: str | None) -> str | None:
    raw = (filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    return f"/uploads/hotel/guest_documents/{raw}"


def save_guest_id_document(upload: UploadFile, static_root: Path) -> str:
    if not upload or not upload.filename:
        raise ValueError("لم تُرفع وثيقة.")
    ext = Path(upload.filename).suffix.lower()
    if ext not in _GUEST_DOC_EXT:
        raise ValueError("صيغة الوثيقة غير مدعومة (jpg, png, webp, pdf).")
    data = upload.file.read()
    if len(data) > _GUEST_DOC_MAX:
        raise ValueError("حجم الوثيقة أكبر من 3 ميغابايت.")
    dest_dir = static_root / "uploads" / _GUEST_DOC_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/guest_documents/{fname}"


_PAY_PROOF_EXT = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
_PAY_PROOF_MAX = 3 * 1024 * 1024
_PAY_PROOF_DIR = Path("hotel") / "payment_proofs"


def payment_proof_public_url(filename: str | None) -> str | None:
    raw = (filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    if raw.startswith("uploads/"):
        return f"/{raw}"
    return f"/uploads/hotel/payment_proofs/{raw}"


def save_hotel_payment_proof(upload: UploadFile, static_root: Path) -> str:
    """صورة/ملف إيصال التحويل المصرفي المرفق بدفعة حجز."""
    if not upload or not upload.filename:
        raise ValueError("لم يُرفع إيصال الإيداع.")
    ext = Path(upload.filename).suffix.lower()
    if ext not in _PAY_PROOF_EXT:
        raise ValueError("صيغة إيصال الإيداع غير مدعومة (jpg, png, webp, pdf).")
    data = upload.file.read()
    if len(data) > _PAY_PROOF_MAX:
        raise ValueError("حجم إيصال الإيداع أكبر من 3 ميغابايت.")
    dest_dir = static_root / "uploads" / _PAY_PROOF_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/payment_proofs/{fname}"


_SVC_INV_EXT = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
_SVC_INV_MAX = 3 * 1024 * 1024
_SVC_INV_DIR = Path("hotel") / "service_invoices"


def service_invoice_public_url(filename: str | None) -> str | None:
    raw = (filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    if raw.startswith("uploads/"):
        return f"/{raw}"
    return f"/uploads/hotel/service_invoices/{raw}"


def save_booking_service_invoice(upload: UploadFile, static_root: Path) -> str:
    """صورة/ملف فاتورة مشتريات أو خدمة أخرى مرفقة ببند الحجز."""
    if not upload or not upload.filename:
        raise ValueError("لم يُرفع ملف الفاتورة.")
    ext = Path(upload.filename).suffix.lower()
    if ext not in _SVC_INV_EXT:
        raise ValueError("صيغة الفاتورة غير مدعومة (jpg, png, webp, pdf).")
    data = upload.file.read()
    if len(data) > _SVC_INV_MAX:
        raise ValueError("حجم الفاتورة أكبر من 3 ميغابايت.")
    dest_dir = static_root / "uploads" / _SVC_INV_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/service_invoices/{fname}"


_AGR_REQ_EXT = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
_AGR_REQ_MAX = 8 * 1024 * 1024
_AGR_REQ_DIR = Path("hotel") / "agreement_requests"


def agreement_request_public_url(filename: str | None) -> str | None:
    raw = (filename or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("/uploads/"):
        return raw
    if raw.startswith("/static/"):
        return raw
    if raw.startswith("hotel/"):
        return f"/uploads/{raw}"
    return f"/uploads/hotel/agreement_requests/{raw}"


def save_agreement_request_file(upload: UploadFile, static_root: Path) -> str:
    if not upload or not upload.filename:
        raise ValueError("ارفع صورة أو ملف PDF لطلب الشركة الكتابي.")
    ext = Path(upload.filename).suffix.lower()
    if ext not in _AGR_REQ_EXT:
        raise ValueError("صيغة المرفق غير مدعومة (jpg, png, webp, pdf).")
    data = upload.file.read()
    if len(data) > _AGR_REQ_MAX:
        raise ValueError("حجم المرفق أكبر من 8 ميغابايت.")
    dest_dir = static_root / "uploads" / _AGR_REQ_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{uuid.uuid4().hex}{ext}"
    path = dest_dir / fname
    path.write_bytes(data)
    return f"hotel/agreement_requests/{fname}"

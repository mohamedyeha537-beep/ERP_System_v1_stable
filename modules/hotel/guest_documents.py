"""رفع وثائق هوية النزلاء مع الحجز."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from modules.hotel.booking_models import HotelBooking
from modules.hotel.booking_service import BookingError
from modules.hotel.uploads import save_guest_id_document

_STATIC_ROOT = Path(__file__).resolve().parents[2] / "app" / "static"


def guest_document_view_path(booking_id: int, guest_id: int) -> str:
    return f"/admin/hotel/bookings/{int(booking_id)}/guest-document?guest_id={int(guest_id)}"


def guest_has_document(guest) -> bool:
    return bool((getattr(guest, "id_document_filename", None) or "").strip())


def guest_document_file_url(filename: str | None) -> str | None:
    from modules.hotel.uploads import guest_id_document_public_url

    return guest_id_document_public_url(filename)


def guest_document_is_pdf(filename: str | None) -> bool:
    return (filename or "").strip().lower().endswith(".pdf")


def _row_value(values: list, index: int) -> str:
    if index >= len(values):
        return ""
    return str(values[index] or "").strip()


def _as_upload(value) -> UploadFile | None:
    """request.form() يعيد starlette.UploadFile وليس fastapi.UploadFile."""
    if isinstance(value, UploadFile):
        return value
    return None


def _file_for_row(form, index: int) -> UploadFile | None:
    """ملف الوثيقة لصف النزيل — مفهرس لتفادي انزياح القائمة عند multipart."""
    indexed = _as_upload(form.get(f"staying_guest_id_document_{index}"))
    if indexed is not None and (indexed.filename or "").strip():
        return indexed
    files = form.getlist("staying_guest_id_document")
    if index < len(files):
        upload = _as_upload(files[index])
        if upload is not None and (upload.filename or "").strip():
            return upload
    return None


def _row_has_partial_data(
    *,
    name: str,
    id_number: str,
    id_type: str,
    nationality: str,
    phone: str,
    address: str,
    file: UploadFile | None,
) -> bool:
    if name:
        return True
    if id_number or id_type or nationality or phone or address:
        return True
    return bool(file and (file.filename or "").strip())


def validate_staying_guests_form(form, *, require_documents: bool = True) -> None:
    """يتحقق من اكتمال بيانات النزلاء ووثائقهم قبل إنشاء الحجز."""
    names = form.getlist("staying_guest_name")
    id_numbers = form.getlist("staying_guest_id_number")
    id_types = form.getlist("staying_guest_id_type")
    nationalities = form.getlist("staying_guest_nationality")
    addresses = form.getlist("staying_guest_address")
    phones = form.getlist("staying_guest_phone")

    guests_found = 0
    for i, raw_name in enumerate(names):
        name = (raw_name or "").strip()
        id_number = _row_value(id_numbers, i)
        id_type = _row_value(id_types, i)
        nationality = _row_value(nationalities, i)
        phone = _row_value(phones, i)
        address = _row_value(addresses, i)
        upload = _file_for_row(form, i)

        if not _row_has_partial_data(
            name=name,
            id_number=id_number,
            id_type=id_type,
            nationality=nationality,
            phone=phone,
            address=address,
            file=upload,
        ):
            continue

        guests_found += 1
        label = f"نزيل {guests_found}"

        if not name:
            raise BookingError(f"{label}: الاسم الكامل مطلوب.")
        if not id_number:
            raise BookingError(f"{label} ({name}): رقم الهوية / الجواز مطلوب.")
        if not id_type:
            raise BookingError(f"{label} ({name}): نوع الوثيقة مطلوب.")
        if not nationality:
            raise BookingError(f"{label} ({name}): الجنسية مطلوبة.")
        if not phone:
            raise BookingError(f"{label} ({name}): الهاتف مطلوب.")
        if not address:
            raise BookingError(f"{label} ({name}): قادم من مطلوب.")
        if require_documents and (upload is None or not (upload.filename or "").strip()):
            raise BookingError(f"{label} ({name}): إرفاق صورة/مسح الوثيقة مطلوب.")

    if guests_found == 0:
        raise BookingError("أدخل نزيلاً واحداً على الأقل في الشقة مع بياناته كاملة.")


def _guests_for_booking(db: Session, booking: HotelBooking) -> list:
    """نزلاء الحجز مرتّبين — من العلاقة أو من DB إن كانت المجموعة فارغة بعد sync."""
    from modules.hotel.booking_models import HotelBookingGuest

    guests = sorted(
        list(booking.guests or []),
        key=lambda g: (g.id is None, g.id or 0),
    )
    if guests:
        return guests
    if not getattr(booking, "id", None):
        return []
    return list(
        db.query(HotelBookingGuest)
        .filter(HotelBookingGuest.booking_id == booking.id)
        .order_by(HotelBookingGuest.id.asc())
        .all()
    )


def attach_staying_guest_documents(
    db: Session,
    booking: HotelBooking,
    form,
    *,
    require_documents: bool = True,
) -> None:
    """يربط ملفات staying_guest_id_document بالنزلاء حسب ترتيب الصفوف."""
    names = form.getlist("staying_guest_name")
    db.flush()
    guests = _guests_for_booking(db, booking)
    gi = 0
    for i, raw_name in enumerate(names):
        if not (raw_name or "").strip():
            continue
        if gi >= len(guests):
            break
        guest = guests[gi]
        gi += 1
        upload = _file_for_row(form, i)
        if upload is None:
            continue
        guest.id_document_filename = save_guest_id_document(upload, _STATIC_ROOT)
    db.flush()
    guests = _guests_for_booking(db, booking)
    if require_documents:
        if not guests:
            raise BookingError("تعذّر ربط وثائق الهوية — لم يُحفظ نزلاء الحجز.")
        missing = [
            g.full_name for g in guests if not (g.id_document_filename or "").strip()
        ]
        if missing:
            raise BookingError(
                "إرفاق وثيقة الهوية مطلوب لكل نزيل: " + "، ".join(missing[:5])
            )


def save_guest_id_document_upload(
    db: Session,
    booking: HotelBooking,
    guest_id: int,
    upload: UploadFile,
) -> str:
    """رفع أو استبدال وثيقة نزيل من صفحة الحجز."""
    guest = next((g for g in (booking.guests or []) if g.id == guest_id), None)
    if guest is None:
        raise BookingError("النزيل غير موجود في هذا الحجز.")
    filename = save_guest_id_document(upload, _STATIC_ROOT)
    guest.id_document_filename = filename
    db.flush()
    return filename

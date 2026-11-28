"""مشتريات/خدمات أخرى حرّة على الحجز مع فاتورة اختيارية."""
from __future__ import annotations

import io
import os
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_DB_NAME = f"./tests/test_other_purchase_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")

from app.main import create_app  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.authz.models import User  # noqa: E402
from modules.hotel.booking_models import BookingStatus, GuestType, HotelBookingService  # noqa: E402
from modules.hotel.booking_service import (  # noqa: E402
    add_booking_service,
    check_in_booking,
    confirm_booking,
    create_booking,
    record_payment,
)
from modules.hotel.models import HotelRoom, HotelRoomType  # noqa: E402
from modules.hotel.uploads import save_booking_service_invoice  # noqa: E402
from modules.payments.service import ensure_hotel_reception_payment_methods  # noqa: E402
from sqlalchemy import select  # noqa: E402


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture
def db():
    _fresh_db()
    app = create_app()
    with TestClient(app):
        Session = get_session_factory()
        with Session() as session:
            yield session
            session.rollback()
    _fresh_db()


def _uid(db) -> int:
    return int(db.query(User).filter(User.username == "admin").one().id)


def _checked_in_booking(db):
    rt = HotelRoomType(
        name_ar=f"T-{uuid.uuid4().hex[:5]}",
        base_price=Decimal("100.000"),
        is_active=True,
    )
    db.add(rt)
    db.flush()
    room = HotelRoom(
        number=f"R{uuid.uuid4().hex[:4]}",
        room_type_id=int(rt.id),
        is_active=True,
    )
    db.add(room)
    db.flush()
    uid = _uid(db)
    today = date.today()
    b = create_booking(
        db,
        guest_type=GuestType.INDIVIDUAL,
        guest_name="مشترى",
        guest_phone=f"091{uuid.uuid4().hex[:7]}",
        guest_email=None,
        check_in=today,
        check_out=today + timedelta(days=2),
        room_type_id=int(rt.id),
        room_id=int(room.id),
        adults=1,
        children=0,
        user_id=uid,
        notify_created=False,
    )
    recv = ensure_hotel_reception_payment_methods(db)
    record_payment(
        db,
        int(b.id),
        amount=Decimal("200.000"),
        payment_method_id=int(recv["CASH"].id),
        is_deposit=True,
        user_id=uid,
        notify=False,
    )
    confirm_booking(db, int(b.id), user_id=uid)
    check_in_booking(db, int(b.id), room_id=int(room.id), user_id=uid)
    db.flush()
    return b


def test_other_purchase_free_price_and_invoice(db, tmp_path):
    b = _checked_in_booking(db)
    assert b.booking_status == BookingStatus.CHECKED_IN

    class _Up:
        filename = "receipt.jpg"

        def __init__(self):
            self.file = io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 80)

    inv = save_booking_service_invoice(_Up(), Path(tmp_path))
    assert inv.startswith("hotel/service_invoices/")
    assert (Path(tmp_path) / "uploads" / inv).is_file()

    svc = add_booking_service(
        db,
        int(b.id),
        name_ar="شراء أدوات نظافة",
        quantity=Decimal("1"),
        unit_price=Decimal("45.500"),
        user_id=_uid(db),
        notify=False,
        service_code="OTHER",
        invoice_filename=inv,
    )
    db.flush()
    assert Decimal(str(svc.line_total)) == Decimal("45.500")
    assert (svc.service_code or "").upper() == "OTHER"
    assert getattr(svc, "invoice_filename", None) == inv

    rows = db.scalars(
        select(HotelBookingService).where(HotelBookingService.booking_id == int(b.id))
    ).all()
    other = [r for r in rows if (r.service_code or "").upper() == "OTHER"]
    assert len(other) == 1
    assert other[0].name_ar == "شراء أدوات نظافة"

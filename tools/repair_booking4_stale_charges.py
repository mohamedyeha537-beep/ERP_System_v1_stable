"""فصل فواتير المطعm القديمة عن حجز #4."""
from __future__ import annotations

import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("PYTHONNOUSERSITE", "1")

from app.main import app  # noqa: F401 — loads all ORM mappers
from infra.db import get_session_factory
from modules.hotel.room_charge_admin import (
    list_stale_room_charges_for_booking,
    repair_stale_room_charges_for_booking,
)

BOOKING_ID = 4

Session = get_session_factory()
with Session() as db:
    before = len(list_stale_room_charges_for_booking(db, BOOKING_ID))
    print("stale_before", before)
    if before:
        n = repair_stale_room_charges_for_booking(db, BOOKING_ID, user_id=None)
        db.commit()
        print("detached", n)
    after = len(list_stale_room_charges_for_booking(db, BOOKING_ID))
    print("stale_after", after)

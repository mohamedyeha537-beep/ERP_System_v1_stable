"""أحداث نشاط الجلسات — جدول موحّد عبر المجالات."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from infra.db import Base

DOMAIN_RESTAURANT = "restaurant"
DOMAIN_HOTEL = "hotel"
DOMAIN_LAUNDRY = "laundry"

ACTION_LINE_ADD = "line_add"
ACTION_LINE_REMOVE = "line_remove"
ACTION_QTY_CHANGE = "qty_change"
ACTION_PRICE_CHANGE = "price_change"
ACTION_CHARGE = "charge"
ACTION_VOID = "void"
ACTION_PAYMENT = "payment"
ACTION_SERVICE_ADD = "service_add"
ACTION_AUDIT = "audit"


class SessionActivityEvent(Base):
    __tablename__ = "session_activity_events"
    __table_args__ = (
        Index(
            "ix_session_activity_domain_shift_created",
            "domain",
            "shift_id",
            "created_at",
        ),
        Index("ix_session_activity_domain_created", "domain", "created_at"),
        Index("ix_session_activity_actor_emp_created", "actor_employee_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    domain: Mapped[str] = mapped_column(String(24), index=True)
    shift_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    actor_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    actor_employee_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    actor_name: Mapped[str | None] = mapped_column(String(160), nullable=True)

    action: Mapped[str] = mapped_column(String(40), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    summary_ar: Mapped[str] = mapped_column(String(400))
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

"""أصناف المغسلة — اسم واحد مع أسعار غسيل / مكوى / غسيل ومكوى."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from infra.db import Base

LAUNDRY_OPTION_WASH = "wash"
LAUNDRY_OPTION_PRESS = "press"
LAUNDRY_OPTION_WASH_PRESS = "wash_press"

LAUNDRY_OPTION_LABELS: dict[str, str] = {
    LAUNDRY_OPTION_WASH: "غسيل",
    LAUNDRY_OPTION_PRESS: "مكوى",
    LAUNDRY_OPTION_WASH_PRESS: "غسيل ومكوى",
}

LAUNDRY_STATUS_RECEIVED = "RECEIVED"
LAUNDRY_STATUS_IN_PROGRESS = "IN_PROGRESS"
LAUNDRY_STATUS_READY = "READY"
LAUNDRY_STATUS_DELIVERED = "DELIVERED"

LAUNDRY_STATUSES: tuple[str, ...] = (
    LAUNDRY_STATUS_RECEIVED,
    LAUNDRY_STATUS_IN_PROGRESS,
    LAUNDRY_STATUS_READY,
    LAUNDRY_STATUS_DELIVERED,
)

LAUNDRY_STATUS_LABELS: dict[str, str] = {
    LAUNDRY_STATUS_RECEIVED: "تم الاستلام",
    LAUNDRY_STATUS_IN_PROGRESS: "قيد التنفيذ",
    LAUNDRY_STATUS_READY: "جاهزة",
    LAUNDRY_STATUS_DELIVERED: "تم التسليم",
}


class HotelLaundryItem(Base):
    """صنف مغسلة (قميص، بنطلون، …) بأسعار خيارات متعددة + مستعجل."""

    __tablename__ = "hotel_laundry_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name_ar: Mapped[str] = mapped_column(String(160), index=True)
    price_wash: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_press: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_wash_press: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_wash_express: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_press_express: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_wash_press_express: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 3), nullable=True
    )
    icon_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

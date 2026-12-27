"""مخزن مستلزمات الفندق — صرف استهلاك بإذن صرف."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infra.db import Base

HOTEL_SUPPLY_NOTE = "مستلزم فندق"


class HotelSupplyIssue(Base):
    """مستند خصم استهلاك يدوي من مخزن الفندق."""

    __tablename__ = "hotel_supply_issues"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True
    )
    issued_to: Mapped[str | None] = mapped_column(String(160), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True
    )

    lines = relationship(
        "HotelSupplyIssueLine",
        back_populates="issue",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class HotelSupplyIssueLine(Base):
    __tablename__ = "hotel_supply_issue_lines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        ForeignKey("hotel_supply_issues.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="RESTRICT"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    stock_movement_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_movements.id", ondelete="SET NULL"), nullable=True
    )

    issue = relationship("HotelSupplyIssue", back_populates="lines")
    product = relationship("Product", foreign_keys=[product_id])


class HotelHousekeepingKitLine(Base):
    """كمية تُخصم من مخزن الفندق عند تعليم الشقة جاهزة بعد التنظيف."""

    __tablename__ = "hotel_housekeeping_kit_lines"
    __table_args__ = (
        UniqueConstraint("product_id", name="uq_hotel_hk_kit_product"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4))

    product = relationship("Product", foreign_keys=[product_id])


class HotelLaundryRecipeLine(Base):
    """مواد مغسلة تُخصم لكل قطعة من صنف المغسلة."""

    __tablename__ = "hotel_laundry_recipe_lines"
    __table_args__ = (
        UniqueConstraint(
            "laundry_item_id", "product_id", name="uq_hotel_laundry_recipe_item_product"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    laundry_item_id: Mapped[int] = mapped_column(
        ForeignKey("hotel_laundry_items.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4))

    product = relationship("Product", foreign_keys=[product_id])
    laundry_item = relationship("HotelLaundryItem", foreign_keys=[laundry_item_id])


class HotelLaundryConsumption(Base):
    """خصم مواد طلب مغسلة مرة واحدة — يمنع التكرار عند تغيّر الحالة."""

    __tablename__ = "hotel_laundry_consumptions"
    __table_args__ = (
        UniqueConstraint("service_id", name="uq_hotel_laundry_consumption_service"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    lines = relationship(
        "HotelLaundryConsumptionLine",
        back_populates="consumption",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class HotelLaundryConsumptionLine(Base):
    __tablename__ = "hotel_laundry_consumption_lines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    consumption_id: Mapped[int] = mapped_column(
        ForeignKey("hotel_laundry_consumptions.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="RESTRICT"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    stock_movement_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_movements.id", ondelete="SET NULL"), nullable=True
    )

    consumption = relationship("HotelLaundryConsumption", back_populates="lines")

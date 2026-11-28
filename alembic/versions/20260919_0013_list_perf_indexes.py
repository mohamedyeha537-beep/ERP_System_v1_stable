"""Performance indexes for bookings/receivables/payables list paths.

Revision ID: 20260919_0013
Revises: 20260919_0012
Create Date: 2026-09-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260919_0013"
down_revision = "20260919_0012"
branch_labels = None
depends_on = None


def _index_exists(inspector, table: str, name: str) -> bool:
    try:
        return any(ix["name"] == name for ix in inspector.get_indexes(table))
    except Exception:
        return False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # قيود غرفة مفتوحة مجمّعة حسب الحجز (قوائم الحجوزات/اللوحة)
    if not _index_exists(
        inspector, "hotel_room_charges", "ix_room_charges_booking_settled"
    ):
        op.create_index(
            "ix_room_charges_booking_settled",
            "hotel_room_charges",
            ["booking_id", "is_settled"],
        )

    # مستحقات مفتوحة حسب الحالة (شارات + قائمة الذمم)
    if not _index_exists(
        inspector, "hotel_booking_debts", "ix_hotel_booking_debts_status"
    ):
        op.create_index(
            "ix_hotel_booking_debts_status",
            "hotel_booking_debts",
            ["status"],
        )

    # مدفوعات شراء مجمّعة للذمم الدائنة
    if not _index_exists(
        inspector, "purchase_payments", "ix_purchase_payments_purchase_id"
    ):
        # غالباً موجود كـ FK index — أنشئ فقط إن غاب
        op.create_index(
            "ix_purchase_payments_purchase_id",
            "purchase_payments",
            ["purchase_id"],
        )

    # ولاء REDEEM حسب الفاتورة (ذمم مدينة)
    if not _index_exists(
        inspector, "loyalty_transactions", "ix_loyalty_txn_sale_kind"
    ):
        op.create_index(
            "ix_loyalty_txn_sale_kind",
            "loyalty_transactions",
            ["sale_id", "kind"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table, name in (
        ("loyalty_transactions", "ix_loyalty_txn_sale_kind"),
        ("purchase_payments", "ix_purchase_payments_purchase_id"),
        ("hotel_booking_debts", "ix_hotel_booking_debts_status"),
        ("hotel_room_charges", "ix_room_charges_booking_settled"),
    ):
        if _index_exists(inspector, table, name):
            op.drop_index(name, table_name=table)

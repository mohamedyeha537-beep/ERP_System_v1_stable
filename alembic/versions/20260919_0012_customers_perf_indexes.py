"""Performance indexes for customers list and bulk stats.

Revision ID: 20260919_0012
Revises: 20260610_0011
Create Date: 2026-09-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260919_0012"
down_revision = "20260610_0011"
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

    # قائمة العملاء: فلتر نشط/مجال + ترتيب last_visit_at
    if not _index_exists(inspector, "customers", "ix_customers_active_domain_visit"):
        op.create_index(
            "ix_customers_active_domain_visit",
            "customers",
            ["is_active", "business_domain", "last_visit_at"],
        )

    # إحصائيات مجمّعة: مبيعات مكتملة لكل عميل
    if not _index_exists(inspector, "sales", "ix_sales_customer_status"):
        op.create_index(
            "ix_sales_customer_status",
            "sales",
            ["customer_id", "status"],
        )

    # ديون حجوزات مفتوحة مجمّعة
    if not _index_exists(
        inspector, "hotel_booking_debts", "ix_hotel_booking_debts_booking_status"
    ):
        op.create_index(
            "ix_hotel_booking_debts_booking_status",
            "hotel_booking_debts",
            ["booking_id", "status"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _index_exists(
        inspector, "hotel_booking_debts", "ix_hotel_booking_debts_booking_status"
    ):
        op.drop_index(
            "ix_hotel_booking_debts_booking_status",
            table_name="hotel_booking_debts",
        )
    if _index_exists(inspector, "sales", "ix_sales_customer_status"):
        op.drop_index("ix_sales_customer_status", table_name="sales")
    if _index_exists(inspector, "customers", "ix_customers_active_domain_visit"):
        op.drop_index("ix_customers_active_domain_visit", table_name="customers")

"""Indexes for booking lookup + POS poll hot paths.

Revision ID: 20260919_0014
Revises: 20260919_0013
Create Date: 2026-09-19

Evidence:
- lookup-customer: phone prefix + name/company LIKE under load
- /pos/kds-rejected.json: status + delivery_status filter
- /pos/web-chat-rails: order_phase + last_message_at ordering
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260919_0014"
down_revision = "20260919_0013"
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

    if not _index_exists(inspector, "customers", "ix_customers_name"):
        op.create_index("ix_customers_name", "customers", ["name"])

    if not _index_exists(inspector, "customers", "ix_customers_company_name"):
        op.create_index("ix_customers_company_name", "customers", ["company_name"])

    if not _index_exists(
        inspector, "kitchen_tickets", "ix_kitchen_tickets_status_delivery"
    ):
        op.create_index(
            "ix_kitchen_tickets_status_delivery",
            "kitchen_tickets",
            ["status", "delivery_status", "served_at"],
        )

    if not _index_exists(
        inspector, "web_chat_sessions", "ix_web_chat_sessions_phase_msg"
    ):
        op.create_index(
            "ix_web_chat_sessions_phase_msg",
            "web_chat_sessions",
            ["order_phase", "last_message_at"],
        )

    if not _index_exists(
        inspector, "hotel_bookings", "ix_hotel_bookings_guest_name"
    ):
        op.create_index(
            "ix_hotel_bookings_guest_name",
            "hotel_bookings",
            ["guest_name"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table, name in (
        ("hotel_bookings", "ix_hotel_bookings_guest_name"),
        ("web_chat_sessions", "ix_web_chat_sessions_phase_msg"),
        ("kitchen_tickets", "ix_kitchen_tickets_status_delivery"),
        ("customers", "ix_customers_company_name"),
        ("customers", "ix_customers_name"),
    ):
        if _index_exists(inspector, table, name):
            op.drop_index(name, table_name=table)

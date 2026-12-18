"""spending snapshots

Revision ID: 20261218_0004
Revises: 20261217_0003
Create Date: 2026-12-18 00:00:00

Phase 3 stores only category-level monthly totals. No transaction rows,
merchant names, locations, account numbers, or balances are persisted.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261218_0004"
down_revision: str | None = "20261217_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "spending_snapshots",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("category_key", sa.String(length=64), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "currency",
            sa.CHAR(length=3),
            server_default=sa.text("'USD'::character(3)"),
            nullable=False,
        ),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(category_key) > 0",
            name="ck_spending_snapshots_category_key_not_empty",
        ),
        sa.CheckConstraint(
            "total_amount >= 0",
            name="ck_spending_snapshots_total_amount_non_negative",
        ),
        sa.CheckConstraint(
            "currency = 'USD'",
            name="ck_spending_snapshots_currency_usd",
        ),
        sa.CheckConstraint(
            "period_start <= period_end",
            name="ck_spending_snapshots_period_range_valid",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_spending_snapshots_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_spending_snapshots"),
        sa.UniqueConstraint(
            "user_id",
            "period_start",
            "category_key",
            name="uq_spending_snapshots_user_id",
        ),
    )
    op.create_index(
        "ix_spending_snapshots_user_id",
        "spending_snapshots",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_spending_snapshots_user_period",
        "spending_snapshots",
        ["user_id", "period_start"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_spending_snapshots_user_period", table_name="spending_snapshots")
    op.drop_index("ix_spending_snapshots_user_id", table_name="spending_snapshots")
    op.drop_table("spending_snapshots")

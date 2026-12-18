"""advice runs, feedback, and user settings

Revision ID: 20261218_0005
Revises: 20261218_0004
Create Date: 2026-12-18 00:00:00

Phase 4 stores the advice pause switch, validated advice output with only the
canonical payload hash, and structured feedback (no free-text columns).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261218_0005"
down_revision: str | None = "20261218_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADVICE_RUN_STATUSES = ("completed", "fallback", "failed")
ADVICE_FEEDBACK_ACTIONS = ("helpful", "not_for_me", "dismiss")


def upgrade() -> None:
    advice_run_status = postgresql.ENUM(
        *ADVICE_RUN_STATUSES,
        name="advice_run_status",
        create_type=False,
    )
    advice_run_status.create(op.get_bind(), checkfirst=True)
    advice_feedback_action = postgresql.ENUM(
        *ADVICE_FEEDBACK_ACTIONS,
        name="advice_feedback_action",
        create_type=False,
    )
    advice_feedback_action.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "user_settings",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "advice_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_settings_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_settings"),
    )

    op.create_table(
        "advice_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("status", advice_run_status, nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "period_start <= period_end",
            name="ck_advice_runs_period_range_valid",
        ),
        sa.CheckConstraint(
            "length(input_hash) = 64",
            name="ck_advice_runs_input_hash_len",
        ),
        sa.CheckConstraint(
            "length(model) > 0",
            name="ck_advice_runs_model_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_advice_runs_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_advice_runs"),
    )
    op.create_index("ix_advice_runs_user_id", "advice_runs", ["user_id"], unique=False)
    op.create_index(
        "ix_advice_runs_user_period",
        "advice_runs",
        ["user_id", "period_start", "period_end"],
        unique=False,
    )

    op.create_table(
        "advice_feedback",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("advice_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("suggestion_id", sa.String(length=64), nullable=False),
        sa.Column("category_key", sa.String(length=64), nullable=False),
        sa.Column("action", advice_feedback_action, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(suggestion_id) > 0",
            name="ck_advice_feedback_suggestion_id_not_empty",
        ),
        sa.CheckConstraint(
            "length(category_key) > 0",
            name="ck_advice_feedback_category_key_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["advice_run_id"],
            ["advice_runs.id"],
            name="fk_advice_feedback_advice_run_id_advice_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_advice_feedback_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_advice_feedback"),
    )
    op.create_index("ix_advice_feedback_user_id", "advice_feedback", ["user_id"], unique=False)
    op.create_index(
        "ix_advice_feedback_advice_run_id",
        "advice_feedback",
        ["advice_run_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_advice_feedback_advice_run_id", table_name="advice_feedback")
    op.drop_index("ix_advice_feedback_user_id", table_name="advice_feedback")
    op.drop_table("advice_feedback")
    op.drop_index("ix_advice_runs_user_period", table_name="advice_runs")
    op.drop_index("ix_advice_runs_user_id", table_name="advice_runs")
    op.drop_table("advice_runs")
    op.drop_table("user_settings")
    postgresql.ENUM(
        *ADVICE_FEEDBACK_ACTIONS,
        name="advice_feedback_action",
        create_type=False,
    ).drop(op.get_bind(), checkfirst=True)
    postgresql.ENUM(
        *ADVICE_RUN_STATUSES,
        name="advice_run_status",
        create_type=False,
    ).drop(op.get_bind(), checkfirst=True)

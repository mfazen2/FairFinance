"""plaid items and webhook events

Revision ID: 20261217_0003
Revises: 20261209_0002
Create Date: 2026-12-17 00:00:00

Phase 2 stores encrypted Plaid access tokens (ciphertext, nonce, key version)
plus Plaid item/institution identifiers, connection status, and deduplicated
webhook event metadata. No raw transactions or account data are stored.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261217_0003"
down_revision: str | None = "20261209_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLAID_ITEM_STATUSES = ("active", "login_required", "error", "revoked")


def upgrade() -> None:
    plaid_item_status = postgresql.ENUM(
        *PLAID_ITEM_STATUSES,
        name="plaid_item_status",
        create_type=False,
    )
    plaid_item_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "plaid_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plaid_item_id", sa.String(length=255), nullable=False),
        sa.Column("institution_id", sa.String(length=255), nullable=False),
        sa.Column("access_token_ct", sa.LargeBinary(), nullable=False),
        sa.Column("access_token_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("token_key_version", sa.SmallInteger(), nullable=False),
        sa.Column(
            "status",
            plaid_item_status,
            server_default=sa.text("'active'::plaid_item_status"),
            nullable=False,
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(plaid_item_id) > 0",
            name="ck_plaid_items_plaid_item_id_not_empty",
        ),
        sa.CheckConstraint(
            "length(institution_id) > 0", name="ck_plaid_items_institution_id_not_empty"
        ),
        sa.CheckConstraint(
            "octet_length(access_token_nonce) = 12",
            name="ck_plaid_items_access_token_nonce_len",
        ),
        sa.CheckConstraint(
            "octet_length(access_token_ct) > 0",
            name="ck_plaid_items_access_token_ct_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_plaid_items_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_plaid_items"),
        sa.UniqueConstraint("plaid_item_id", name="uq_plaid_items_plaid_item_id"),
    )
    op.create_index("ix_plaid_items_user_id", "plaid_items", ["user_id"], unique=False)

    op.create_table(
        "webhook_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("plaid_item_id", sa.String(length=255), nullable=True),
        sa.Column("webhook_type", sa.String(length=100), nullable=False),
        sa.Column("webhook_code", sa.String(length=100), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'failed'"),
            nullable=False,
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('processed', 'ignored', 'failed')",
            name="ck_webhook_events_status_valid",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_events"),
        sa.UniqueConstraint("payload_sha256", name="uq_webhook_events_payload_sha256"),
    )


def downgrade() -> None:
    op.drop_table("webhook_events")
    op.drop_table("plaid_items")
    postgresql.ENUM(
        *PLAID_ITEM_STATUSES,
        name="plaid_item_status",
        create_type=False,
    ).drop(op.get_bind(), checkfirst=True)

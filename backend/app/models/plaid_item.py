"""Plaid connections with application-encrypted access tokens.

Only the Plaid item identifier, institution identifier, encrypted token
material, status, and timestamps are stored. Access tokens are never stored
in plaintext, and institution names are resolved on demand rather than saved.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    LargeBinary,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PlaidItemStatus(StrEnum):
    active = "active"
    login_required = "login_required"
    error = "error"
    revoked = "revoked"


class PlaidItem(Base):
    __tablename__ = "plaid_items"
    __table_args__ = (
        CheckConstraint("length(plaid_item_id) > 0", name="plaid_item_id_not_empty"),
        CheckConstraint("length(institution_id) > 0", name="institution_id_not_empty"),
        CheckConstraint("octet_length(access_token_nonce) = 12", name="access_token_nonce_len"),
        CheckConstraint("octet_length(access_token_ct) > 0", name="access_token_ct_not_empty"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    plaid_item_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    institution_id: Mapped[str] = mapped_column(String(255), nullable=False)
    access_token_ct: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    access_token_nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    token_key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[PlaidItemStatus] = mapped_column(
        SAEnum(PlaidItemStatus, name="plaid_item_status"),
        nullable=False,
        default=PlaidItemStatus.active,
        server_default=PlaidItemStatus.active.value,
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

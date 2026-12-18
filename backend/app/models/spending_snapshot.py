"""Monthly category-level spending totals.

Only aggregated totals are stored: no transaction rows, merchant names,
locations, account identifiers, or balances are ever persisted here.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SpendingSnapshot(Base):
    __tablename__ = "spending_snapshots"
    __table_args__ = (
        CheckConstraint("length(category_key) > 0", name="category_key_not_empty"),
        CheckConstraint("total_amount >= 0", name="total_amount_non_negative"),
        CheckConstraint("currency = 'USD'", name="currency_usd"),
        CheckConstraint("period_start <= period_end", name="period_range_valid"),
        UniqueConstraint("user_id", "period_start", "category_key"),
        Index("ix_spending_snapshots_user_period", "user_id", "period_start"),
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
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    category_key: Mapped[str] = mapped_column(String(64), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

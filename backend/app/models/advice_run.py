"""Validated advice runs.

Only the canonical input hash (not the AI payload), validated advice output,
model identifier, status, and timestamps are stored.
"""

import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AdviceRunStatus(StrEnum):
    completed = "completed"
    fallback = "fallback"
    failed = "failed"


class AdviceRun(Base):
    __tablename__ = "advice_runs"
    __table_args__ = (
        CheckConstraint("period_start <= period_end", name="period_range_valid"),
        CheckConstraint("length(input_hash) = 64", name="input_hash_len"),
        CheckConstraint("length(model) > 0", name="model_not_empty"),
        Index("ix_advice_runs_user_period", "user_id", "period_start", "period_end"),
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
    status: Mapped[AdviceRunStatus] = mapped_column(
        SAEnum(AdviceRunStatus, name="advice_run_status"),
        nullable=False,
    )
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

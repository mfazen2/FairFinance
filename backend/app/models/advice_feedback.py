"""Structured advice feedback with no free-text columns."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AdviceFeedbackAction(StrEnum):
    helpful = "helpful"
    not_for_me = "not_for_me"
    dismiss = "dismiss"


class AdviceFeedback(Base):
    __tablename__ = "advice_feedback"
    __table_args__ = (
        CheckConstraint("length(suggestion_id) > 0", name="suggestion_id_not_empty"),
        CheckConstraint("length(category_key) > 0", name="category_key_not_empty"),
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
    advice_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("advice_runs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    suggestion_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category_key: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[AdviceFeedbackAction] = mapped_column(
        SAEnum(AdviceFeedbackAction, name="advice_feedback_action"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

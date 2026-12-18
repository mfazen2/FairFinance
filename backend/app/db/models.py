"""Model registration for Alembic and application imports."""

from app.db.base import Base
from app.models.advice_feedback import AdviceFeedback, AdviceFeedbackAction
from app.models.advice_run import AdviceRun, AdviceRunStatus
from app.models.plaid_item import PlaidItem, PlaidItemStatus
from app.models.spending_snapshot import SpendingSnapshot
from app.models.user import User
from app.models.user_settings import UserSettings
from app.models.webhook_event import WebhookEvent

__all__ = [
    "AdviceFeedback",
    "AdviceFeedbackAction",
    "AdviceRun",
    "AdviceRunStatus",
    "Base",
    "PlaidItem",
    "PlaidItemStatus",
    "SpendingSnapshot",
    "User",
    "UserSettings",
    "WebhookEvent",
]

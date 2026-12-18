"""Model registration for Alembic and application imports."""

from app.db.base import Base
from app.models.plaid_item import PlaidItem, PlaidItemStatus
from app.models.spending_snapshot import SpendingSnapshot
from app.models.user import User
from app.models.webhook_event import WebhookEvent

__all__ = [
    "Base",
    "PlaidItem",
    "PlaidItemStatus",
    "SpendingSnapshot",
    "User",
    "WebhookEvent",
]

"""Response schema for the Plaid webhook endpoint."""

from typing import Literal

from pydantic import BaseModel


class PlaidWebhookResponse(BaseModel):
    status: Literal["processed", "ignored", "duplicate"]

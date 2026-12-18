"""Request and response schemas for Plaid connection endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.models.plaid_item import PlaidItemStatus


class LinkTokenRequest(BaseModel):
    mode: Literal["connect", "update"]
    item_id: UUID | None = None

    @model_validator(mode="after")
    def validate_item_id(self) -> "LinkTokenRequest":
        if self.mode == "update" and self.item_id is None:
            raise ValueError("item_id is required in update mode")
        if self.mode == "connect" and self.item_id is not None:
            raise ValueError("item_id is not allowed in connect mode")
        return self


class LinkTokenResponse(BaseModel):
    link_token: str
    expiration: datetime | None = None


class ExchangeRequest(BaseModel):
    public_token: str = Field(min_length=1, max_length=512)


class ExchangeResponse(BaseModel):
    """Minimal connection summary. Never includes tokens or Plaid item IDs."""

    item_id: UUID
    institution_name: str | None
    status: PlaidItemStatus


class PlaidItemResponse(BaseModel):
    """Connection view for the owner. Institution name is resolved transiently."""

    item_id: UUID
    institution_name: str | None
    status: PlaidItemStatus
    created_at: datetime
    last_synced_at: datetime | None


class PlaidItemsResponse(BaseModel):
    items: list[PlaidItemResponse]

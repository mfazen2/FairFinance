"""Response schemas for the current-user endpoint."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class MeResponse(BaseModel):
    """Minimal local profile. Never includes email, name, or Auth0 claims."""

    id: UUID
    created_at: datetime

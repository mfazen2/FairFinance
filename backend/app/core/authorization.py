"""Object-level authorization helpers.

Repository queries must already filter by the authenticated user's ID. This
helper is a second line of defense and standardizes the required 404 response
for resources the caller does not own.
"""

from typing import Protocol
from uuid import UUID

from fastapi import HTTPException


class OwnedResource(Protocol):
    @property
    def user_id(self) -> UUID: ...


def ensure_owned[ResourceT: OwnedResource](resource: ResourceT | None, user_id: UUID) -> ResourceT:
    """Return an owned resource or raise 404 without revealing its existence."""

    if resource is None or resource.user_id != user_id:
        raise HTTPException(status_code=404, detail="Not found.")
    return resource

"""Current-user endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.dependencies import require_scope
from app.schemas.me import MeResponse
from app.services.users import LocalUser

router = APIRouter(prefix="/v1", tags=["profile"])


@router.get("/me", response_model=MeResponse)
async def me(
    user: Annotated[LocalUser, Depends(require_scope("read:spending"))],
) -> MeResponse:
    """Return the local profile derived from the verified token subject."""

    return MeResponse(id=user.id, created_at=user.created_at)

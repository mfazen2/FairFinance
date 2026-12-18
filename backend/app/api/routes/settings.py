"""User settings endpoints (advice pause switch)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.dependencies import require_scope
from app.schemas.advice import SettingsPatchRequest, SettingsResponse
from app.services.advice_service import AdviceService, get_advice_service
from app.services.users import LocalUser

router = APIRouter(prefix="/v1/settings", tags=["settings"])

WriteAdviceUser = Annotated[LocalUser, Depends(require_scope("write:advice"))]
ReadAdviceUser = Annotated[LocalUser, Depends(require_scope("read:advice"))]
Service = Annotated[AdviceService, Depends(get_advice_service)]


@router.get("", response_model=SettingsResponse)
async def get_settings(
    user: ReadAdviceUser,
    service: Service,
) -> SettingsResponse:
    return SettingsResponse(advice_enabled=await service.get_settings(user))


@router.patch("", response_model=SettingsResponse)
async def update_settings(
    payload: SettingsPatchRequest,
    user: WriteAdviceUser,
    service: Service,
) -> SettingsResponse:
    enabled = await service.update_settings(user, advice_enabled=payload.advice_enabled)
    return SettingsResponse(advice_enabled=enabled)

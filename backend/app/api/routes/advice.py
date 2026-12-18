"""AI advice generation, retrieval, and feedback endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from app.auth.dependencies import require_scope
from app.schemas.advice import (
    AdviceFeedbackRequest,
    AdviceFeedbackResponse,
    AdviceResponse,
)
from app.services.advice_service import AdviceService, get_advice_service
from app.services.users import LocalUser

router = APIRouter(prefix="/v1/advice", tags=["advice"])

WriteAdviceUser = Annotated[LocalUser, Depends(require_scope("write:advice"))]
ReadAdviceUser = Annotated[LocalUser, Depends(require_scope("read:advice"))]
Service = Annotated[AdviceService, Depends(get_advice_service)]


@router.post("", response_model=AdviceResponse)
async def generate_advice(
    user: WriteAdviceUser,
    service: Service,
) -> AdviceResponse:
    return await service.generate(user)


@router.get("/latest", response_model=AdviceResponse)
async def latest_advice(
    user: ReadAdviceUser,
    service: Service,
) -> AdviceResponse:
    return await service.get_latest(user)


@router.get("/{run_id}", response_model=AdviceResponse)
async def get_advice(
    run_id: UUID,
    user: ReadAdviceUser,
    service: Service,
) -> AdviceResponse:
    return await service.get_run(user, run_id)


@router.post("/{run_id}/feedback", response_model=AdviceFeedbackResponse)
async def submit_advice_feedback(
    run_id: UUID,
    payload: AdviceFeedbackRequest,
    user: WriteAdviceUser,
    service: Service,
) -> AdviceFeedbackResponse:
    await service.submit_feedback(
        user,
        run_id=run_id,
        suggestion_id=payload.suggestion_id,
        action=payload.action,
    )
    return AdviceFeedbackResponse()

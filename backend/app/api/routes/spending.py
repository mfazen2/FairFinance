"""Spending summary, refresh, and recurring endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.auth.dependencies import require_scope
from app.schemas.spending import RecurringResponse, SpendingSummaryResponse
from app.services.spending_service import SpendingService, get_spending_service
from app.services.users import LocalUser

router = APIRouter(prefix="/v1/spending", tags=["spending"])

WriteSpendingUser = Annotated[LocalUser, Depends(require_scope("write:spending"))]
ReadSpendingUser = Annotated[LocalUser, Depends(require_scope("read:spending"))]
Service = Annotated[SpendingService, Depends(get_spending_service)]


@router.post("/refresh", response_model=SpendingSummaryResponse)
async def refresh_spending(
    user: WriteSpendingUser,
    service: Service,
) -> SpendingSummaryResponse:
    return await service.refresh(user)


@router.get("/summary", response_model=SpendingSummaryResponse)
async def spending_summary(
    user: ReadSpendingUser,
    service: Service,
    months: Annotated[int, Query(ge=1, le=12)] = 3,
) -> SpendingSummaryResponse:
    return await service.get_summary(user, months=months)


@router.get("/recurring", response_model=RecurringResponse)
async def recurring_services(
    user: ReadSpendingUser,
    service: Service,
) -> RecurringResponse:
    return await service.get_recurring(user)

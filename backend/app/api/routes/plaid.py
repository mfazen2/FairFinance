"""Plaid connection endpoints."""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.auth.dependencies import require_scope
from app.schemas.plaid import (
    ExchangeRequest,
    ExchangeResponse,
    LinkTokenRequest,
    LinkTokenResponse,
    PlaidItemResponse,
    PlaidItemsResponse,
)
from app.services.plaid_service import PlaidService, get_plaid_service
from app.services.users import LocalUser

router = APIRouter(prefix="/v1/plaid", tags=["plaid"])

WriteConnectionsUser = Annotated[LocalUser, Depends(require_scope("write:connections"))]
ReadConnectionsUser = Annotated[LocalUser, Depends(require_scope("read:spending"))]
Service = Annotated[PlaidService, Depends(get_plaid_service)]


@router.post("/link-token", response_model=LinkTokenResponse)
async def create_link_token(
    payload: LinkTokenRequest,
    user: WriteConnectionsUser,
    service: Service,
) -> LinkTokenResponse:
    result = await service.create_link_token(
        user,
        mode=payload.mode,
        item_id=payload.item_id,
    )
    return LinkTokenResponse(link_token=result.link_token, expiration=result.expiration)


@router.post("/exchange", response_model=ExchangeResponse)
async def exchange_public_token(
    payload: ExchangeRequest,
    user: WriteConnectionsUser,
    service: Service,
) -> ExchangeResponse:
    connection = await service.exchange_public_token(user, payload.public_token)
    return ExchangeResponse(
        item_id=connection.item_id,
        institution_name=connection.institution_name,
        status=connection.status,
    )


@router.get("/items", response_model=PlaidItemsResponse)
async def list_items(user: ReadConnectionsUser, service: Service) -> PlaidItemsResponse:
    records = await service.list_items(user)
    names = await asyncio.gather(
        *(service.resolve_institution_name(record.institution_id) for record in records)
    )
    items = [
        PlaidItemResponse(
            item_id=record.id,
            institution_name=institution_name,
            status=record.status,
            created_at=record.created_at,
            last_synced_at=record.last_synced_at,
        )
        for record, institution_name in zip(records, names, strict=True)
    ]
    return PlaidItemsResponse(items=items)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def disconnect_item(
    item_id: UUID,
    user: WriteConnectionsUser,
    service: Service,
) -> Response:
    await service.disconnect(user, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

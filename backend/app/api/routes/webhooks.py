"""External webhook endpoints (authenticated by provider signature, not Auth0)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.schemas.webhooks import PlaidWebhookResponse
from app.services.plaid_webhooks import (
    MAX_WEBHOOK_BODY_BYTES,
    PlaidWebhookService,
    get_plaid_webhook_service,
)

router = APIRouter(prefix="/v1", tags=["webhooks"])

WebhookService = Annotated[PlaidWebhookService, Depends(get_plaid_webhook_service)]


def _payload_too_large() -> AppError:
    return AppError(413, "payload_too_large", "Webhook payload is too large.")


async def _read_limited_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_length = int(declared)
        except ValueError:
            declared_length = 0
        if declared_length > MAX_WEBHOOK_BODY_BYTES:
            raise _payload_too_large()

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_WEBHOOK_BODY_BYTES:
            raise _payload_too_large()
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/webhooks/plaid", response_model=PlaidWebhookResponse)
async def plaid_webhook(request: Request, service: WebhookService) -> PlaidWebhookResponse:
    # Read the raw body before any JSON parsing: the signature binds exact bytes.
    raw_body = await _read_limited_body(request)
    verification = request.headers.get("Plaid-Verification")
    result = await service.process(raw_body, verification)
    return PlaidWebhookResponse(status=result)

"""Plaid connection workflows: Link, exchange, list, reauth, and disconnect."""

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends

from app.config import get_settings
from app.core.authorization import ensure_owned
from app.core.crypto import (
    TokenCipher,
    TokenDecryptionError,
    token_aad,
)
from app.core.errors import AppError
from app.core.rate_limit import SlidingWindowRateLimiter, rate_limit_error
from app.models.plaid_item import PlaidItemStatus
from app.services.plaid_deps import (
    get_plaid_gateway,
    get_plaid_store,
    get_token_cipher,
    not_configured_error,
)
from app.services.plaid_sdk import (
    LinkMode,
    LinkTokenResult,
    PlaidGateway,
    PlaidGatewayError,
    PlaidNotConfiguredError,
)
from app.services.plaid_store import (
    NewPlaidItem,
    PlaidItemAlreadyExistsError,
    PlaidItemRecord,
    PlaidStore,
)
from app.services.spending_service import SpendingService, get_spending_service
from app.services.users import LocalUser

__all__ = [
    "ConnectionSummary",
    "PlaidService",
    "get_plaid_gateway",
    "get_plaid_rate_limiter",
    "get_plaid_service",
    "get_plaid_store",
    "get_token_cipher",
]

logger = logging.getLogger(__name__)

_ERROR_RESPONSES: dict[str, tuple[int, str]] = {
    "reauth_required": (409, "This bank connection needs you to sign in again."),
    "connection_error": (503, "The bank connection service is temporarily unavailable."),
    "rate_limited": (429, "Too many requests. Please try again later."),
    "unsupported_currency": (422, "Only USD bank accounts are supported."),
}


def plaid_error_to_app_error(exc: PlaidGatewayError) -> AppError:
    status_code, message = _ERROR_RESPONSES[exc.kind]
    headers = {"Retry-After": "60"} if exc.kind == "rate_limited" else None
    return AppError(status_code, exc.kind, message, headers=headers)


def _not_configured() -> AppError:
    return not_configured_error()


@dataclass(frozen=True)
class ConnectionSummary:
    item_id: UUID
    institution_name: str | None
    status: PlaidItemStatus


class PlaidService:
    def __init__(
        self,
        *,
        gateway: PlaidGateway,
        store: PlaidStore,
        cipher: TokenCipher,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
        spending_service: SpendingService | None = None,
        rate_limiter: SlidingWindowRateLimiter | None = None,
        link_token_limit_per_hour: int = 10,
        exchange_limit_per_hour: int = 10,
        rate_limit_enabled: bool = True,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._cipher = cipher
        self._client_name = client_name
        self._webhook_url = webhook_url
        self._redirect_uri = redirect_uri
        self._spending_service = spending_service
        self._rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        self._link_token_limit_per_hour = link_token_limit_per_hour
        self._exchange_limit_per_hour = exchange_limit_per_hour
        self._rate_limit_enabled = rate_limit_enabled

    def _enforce_rate_limit(
        self,
        user_id: UUID,
        *,
        bucket: str,
        limit: int,
        message: str,
    ) -> None:
        if not self._rate_limit_enabled:
            return
        retry_after = self._rate_limiter.check(
            user_id,
            bucket=bucket,
            limit=limit,
            window_seconds=3600.0,
        )
        if retry_after is not None:
            raise rate_limit_error(retry_after, message)

    async def create_link_token(
        self,
        user: LocalUser,
        *,
        mode: LinkMode,
        item_id: UUID | None,
    ) -> LinkTokenResult:
        self._enforce_rate_limit(
            user.id,
            bucket="plaid_link_token",
            limit=self._link_token_limit_per_hour,
            message="Too many bank connection requests. Please try again later.",
        )
        access_token: str | None = None
        if mode == "update":
            if item_id is None:
                raise AppError(422, "validation_error", "item_id is required in update mode.")
            found: PlaidItemRecord | None = await self._store.get_owned(item_id, user.id)
            record: PlaidItemRecord = ensure_owned(found, user.id)
            try:
                access_token = self._cipher.decrypt(
                    record.token,
                    aad=token_aad(user.id, record.plaid_item_id),
                )
            except TokenDecryptionError:
                logger.error("Stored Plaid token could not be decrypted")
                raise AppError(
                    503,
                    "service_unavailable",
                    "Bank connection is temporarily unavailable.",
                ) from None
        try:
            return await self._gateway.create_link_token(
                client_user_id=str(user.id),
                mode=mode,
                access_token=access_token,
                client_name=self._client_name,
                webhook_url=self._webhook_url,
                redirect_uri=self._redirect_uri,
            )
        except PlaidNotConfiguredError:
            raise _not_configured() from None
        except PlaidGatewayError as exc:
            logger.warning("Plaid link token request failed: %s", exc.kind)
            raise plaid_error_to_app_error(exc) from None

    async def exchange_public_token(self, user: LocalUser, public_token: str) -> ConnectionSummary:
        self._enforce_rate_limit(
            user.id,
            bucket="plaid_exchange",
            limit=self._exchange_limit_per_hour,
            message="Too many bank connection requests. Please try again later.",
        )
        try:
            exchanged = await self._gateway.exchange_public_token(public_token)
        except PlaidNotConfiguredError:
            raise _not_configured() from None
        except PlaidGatewayError as exc:
            logger.warning("Plaid token exchange failed: %s", exc.kind)
            raise plaid_error_to_app_error(exc) from None

        access_token = exchanged.access_token
        plaid_item_id = exchanged.plaid_item_id
        del exchanged

        try:
            institution_id = await self._gateway.get_item_institution_id(access_token)
        except PlaidNotConfiguredError:
            raise _not_configured() from None
        except PlaidGatewayError as exc:
            # The public token is single-use. Best-effort removal avoids leaving
            # an orphaned Item when the follow-up lookup fails.
            await self._best_effort_remove(access_token)
            logger.warning("Plaid item lookup failed during exchange: %s", exc.kind)
            raise plaid_error_to_app_error(exc) from None

        encrypted = self._cipher.encrypt(
            access_token,
            aad=token_aad(user.id, plaid_item_id),
        )
        del access_token

        try:
            record = await self._store.create(
                NewPlaidItem(
                    user_id=user.id,
                    plaid_item_id=plaid_item_id,
                    institution_id=institution_id,
                    token=encrypted,
                )
            )
        except PlaidItemAlreadyExistsError:
            # Do not call /item/remove here: Plaid's remove revokes the whole
            # Item, which would also break the already-stored connection. The
            # duplicate access token is never persisted and is discarded.
            raise AppError(
                409,
                "already_connected",
                "This bank connection is already linked.",
            ) from None

        if self._spending_service is not None:
            self._spending_service.handle_connect(user)

        institution_name = await self.resolve_institution_name(institution_id)
        return ConnectionSummary(
            item_id=record.id,
            institution_name=institution_name,
            status=record.status,
        )

    async def list_items(self, user: LocalUser) -> list[PlaidItemRecord]:
        return await self._store.list_for_user(user.id)

    async def resolve_institution_name(self, institution_id: str) -> str | None:
        try:
            return await self._gateway.get_institution_name(institution_id)
        except (PlaidNotConfiguredError, PlaidGatewayError) as exc:
            kind = exc.kind if isinstance(exc, PlaidGatewayError) else "not_configured"
            logger.warning("Institution name lookup failed: %s", kind)
            return None

    async def disconnect(self, user: LocalUser, item_id: UUID) -> None:
        found: PlaidItemRecord | None = await self._store.get_owned(item_id, user.id)
        record: PlaidItemRecord = ensure_owned(found, user.id)

        access_token: str | None = None
        try:
            access_token = self._cipher.decrypt(
                record.token,
                aad=token_aad(user.id, record.plaid_item_id),
            )
        except TokenDecryptionError:
            logger.error("Stored Plaid token could not be decrypted during disconnect")

        if access_token is not None:
            await self._best_effort_remove(access_token)
            del access_token

        # Revocation is best-effort; the local token is always removed.
        await self._store.delete_owned(item_id, user.id)
        if self._spending_service is not None:
            await self._spending_service.handle_disconnect(user, item_id=item_id)

    async def _best_effort_remove(self, access_token: str) -> None:
        try:
            await self._gateway.remove_item(access_token)
        except Exception:
            # Revocation is best-effort and must never block local cleanup.
            # Do not log exception text: it may include upstream details.
            logger.warning("Plaid item removal failed; continuing with local cleanup")


@lru_cache
def get_plaid_rate_limiter() -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter()


async def get_plaid_service(
    store: Annotated[PlaidStore, Depends(get_plaid_store)],
    gateway: Annotated[PlaidGateway, Depends(get_plaid_gateway)],
    cipher: Annotated[TokenCipher, Depends(get_token_cipher)],
    spending_service: Annotated[SpendingService, Depends(get_spending_service)],
    rate_limiter: Annotated[SlidingWindowRateLimiter, Depends(get_plaid_rate_limiter)],
) -> PlaidService:
    settings = get_settings()
    return PlaidService(
        gateway=gateway,
        store=store,
        cipher=cipher,
        client_name=settings.plaid_client_name,
        webhook_url=settings.plaid_webhook_url,
        redirect_uri=settings.plaid_redirect_uri,
        spending_service=spending_service,
        rate_limiter=rate_limiter,
        link_token_limit_per_hour=settings.plaid_link_token_limit_per_hour,
        exchange_limit_per_hour=settings.plaid_exchange_limit_per_hour,
        rate_limit_enabled=settings.rate_limit_enabled,
    )

"""Shared FastAPI dependencies for Plaid-backed services.

Kept separate from ``plaid_service`` so spending and connection services can
share the same gateway, store, and token cipher without an import cycle.
"""

import logging
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.crypto import TokenCipher, TokenConfigurationError, decode_token_key
from app.core.errors import AppError
from app.db.session import get_session
from app.services.plaid_sdk import (
    PlaidGateway,
    PlaidSdkGateway,
    UnavailablePlaidGateway,
)
from app.services.plaid_store import PlaidStore, SqlAlchemyPlaidStore

logger = logging.getLogger(__name__)


def not_configured_error() -> AppError:
    return AppError(
        503,
        "service_unavailable",
        "Bank connections are temporarily unavailable.",
    )


@lru_cache
def get_plaid_gateway() -> PlaidGateway:
    settings = get_settings()
    if not settings.plaid_is_configured:
        return UnavailablePlaidGateway()
    return PlaidSdkGateway(
        client_id=settings.plaid_client_id,
        secret=settings.plaid_secret.get_secret_value(),
        env=settings.plaid_env,
    )


@lru_cache
def get_token_cipher() -> TokenCipher:
    settings = get_settings()
    raw_key = settings.token_encryption_key.get_secret_value()
    if not raw_key:
        raise not_configured_error()
    try:
        keys = {
            version: decode_token_key(secret.get_secret_value())
            for version, secret in settings.token_encryption_previous_keys.items()
        }
        keys[settings.token_key_version] = decode_token_key(raw_key)
        return TokenCipher(keys, primary_version=settings.token_key_version)
    except TokenConfigurationError:
        logger.error("Token encryption key is invalid")
        raise not_configured_error() from None


async def get_plaid_store(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PlaidStore:
    return SqlAlchemyPlaidStore(session)

"""FastAPI dependencies for authentication and authorization."""

import logging
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError

from app.auth.jwks import JWKSCache
from app.auth.tokens import (
    AuthConfigurationError,
    JWKSUnavailableError,
    TokenClaims,
    TokenVerificationError,
)
from app.auth.verifier import (
    Auth0TokenVerifier,
    TestTokenVerifier,
    TokenVerifier,
    UnconfiguredTokenVerifier,
)
from app.config import get_settings
from app.services.users import LocalUser, UserStore, get_user_store

logger = logging.getLogger(__name__)

_TEST_ISSUER = "https://test.local/"
_TEST_AUDIENCE = "finance-dashboard-test"

bearer_scheme = HTTPBearer(auto_error=False, description="Auth0 access token")


@lru_cache
def get_jwks_cache() -> JWKSCache:
    settings = get_settings()
    return JWKSCache(
        settings.auth0_jwks_url,
        ttl_seconds=settings.auth_jwks_cache_ttl_seconds,
        min_refresh_seconds=settings.auth_jwks_min_refresh_seconds,
    )


def get_token_verifier() -> TokenVerifier:
    settings = get_settings()
    if settings.auth_test_mode:
        secret = settings.auth_test_secret.get_secret_value()
        if not secret:
            return UnconfiguredTokenVerifier()
        return TestTokenVerifier(
            secret=secret,
            issuer=settings.auth0_issuer or _TEST_ISSUER,
            audience=settings.auth0_audience or _TEST_AUDIENCE,
            leeway_seconds=settings.auth_leeway_seconds,
        )

    if not settings.auth0_is_configured:
        return UnconfiguredTokenVerifier()

    return Auth0TokenVerifier(
        issuer=settings.auth0_issuer,
        audience=settings.auth0_audience,
        jwks=get_jwks_cache(),
        leeway_seconds=settings.auth_leeway_seconds,
    )


Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]
Verifier = Annotated[TokenVerifier, Depends(get_token_verifier)]


async def get_token_claims(credentials: Credentials, verifier: Verifier) -> TokenClaims:
    """Verify the bearer token and return only trusted, typed claims."""

    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        return await verifier.verify(credentials.credentials)
    except AuthConfigurationError:
        logger.error("Authentication is not configured")
        raise HTTPException(
            status_code=503,
            detail="Authentication is temporarily unavailable.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except JWKSUnavailableError:
        logger.warning("Authentication key service is unavailable")
        raise HTTPException(
            status_code=503,
            detail="Authentication is temporarily unavailable.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except TokenVerificationError:
        # Never log the token or its claims. The reason is intentionally generic.
        logger.info("Bearer token rejected")
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


Claims = Annotated[TokenClaims, Depends(get_token_claims)]
Store = Annotated[UserStore, Depends(get_user_store)]


async def _provision_user(claims: TokenClaims, store: UserStore) -> LocalUser:
    try:
        return await store.get_or_create(claims.sub)
    except SQLAlchemyError:
        logger.error("User provisioning failed")
        raise HTTPException(
            status_code=503,
            detail="Your profile is temporarily unavailable.",
        ) from None


async def get_current_user(claims: Claims, store: Store) -> LocalUser:
    """Resolve the local user from the verified ``sub`` claim alone."""

    return await _provision_user(claims, store)


CurrentUser = Annotated[LocalUser, Depends(get_current_user)]
ScopeDependency = Callable[..., Awaitable[LocalUser]]


def require_scope(required_scope: str) -> ScopeDependency:
    """Require an Auth0 API scope before provisioning the local user."""

    async def scope_dependency(claims: Claims) -> TokenClaims:
        if required_scope not in claims.scopes:
            raise HTTPException(status_code=403, detail="Insufficient permissions.")
        return claims

    ScopedClaims = Annotated[TokenClaims, Depends(scope_dependency)]

    async def dependency(claims: ScopedClaims, store: Store) -> LocalUser:
        return await _provision_user(claims, store)

    return dependency

"""Typed exceptions and claim parsing shared by token verifiers."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


class AuthError(Exception):
    """Base class for authentication failures that are safe to map to API errors."""


class AuthConfigurationError(AuthError):
    """Auth0 configuration is missing or invalid."""


class JWKSUnavailableError(AuthError):
    """The Auth0 JWKS endpoint could not provide usable signing keys."""


class TokenVerificationError(AuthError):
    """The bearer token is missing, malformed, expired, or not trusted."""


@dataclass(frozen=True)
class TokenClaims:
    """The subset of Auth0 access-token claims the application trusts."""

    sub: str
    scopes: frozenset[str]
    issuer: str
    audience: tuple[str, ...]
    expires_at: datetime
    issued_at: datetime


def _as_timestamp(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _as_audience(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return ()


def claims_from_payload(payload: Mapping[str, Any]) -> TokenClaims:
    """Convert decoded JWT claims into a typed, minimal object.

    Auth0 puts API permissions in the space-delimited ``scope`` claim. When
    RBAC is enabled it may also expose a ``permissions`` array; accept both.
    Authorization never uses email, name, or other profile claims.
    """

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip() or len(sub) > 255:
        raise TokenVerificationError("invalid subject")

    scope_value = payload.get("scope", "")
    scopes = set(scope_value.split()) if isinstance(scope_value, str) else set()
    permissions = payload.get("permissions", [])
    if isinstance(permissions, list):
        scopes.update(item for item in permissions if isinstance(item, str))

    issuer = payload.get("iss")
    if not isinstance(issuer, str) or not issuer:
        raise TokenVerificationError("invalid issuer")

    audience = _as_audience(payload.get("aud"))
    if not audience:
        raise TokenVerificationError("invalid audience")

    expires_at = _as_timestamp(payload.get("exp"))
    issued_at = _as_timestamp(payload.get("iat"))
    if expires_at is None or issued_at is None:
        raise TokenVerificationError("invalid token timestamps")

    try:
        expires_at_dt = datetime.fromtimestamp(expires_at, tz=UTC)
        issued_at_dt = datetime.fromtimestamp(issued_at, tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise TokenVerificationError("invalid token timestamps") from exc

    return TokenClaims(
        sub=sub,
        scopes=frozenset(scopes),
        issuer=issuer,
        audience=audience,
        expires_at=expires_at_dt,
        issued_at=issued_at_dt,
    )

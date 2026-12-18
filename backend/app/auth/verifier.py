"""Bearer-token verifiers for Auth0 and test-only tokens."""

from typing import Protocol

import jwt

from app.auth.jwks import JWKSCache
from app.auth.tokens import (
    AuthConfigurationError,
    TokenClaims,
    TokenVerificationError,
    claims_from_payload,
)

_REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub"]


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> TokenClaims:
        """Return trusted claims or raise an AuthError subclass."""


class Auth0TokenVerifier:
    """Verify RS256 access tokens against Auth0's JWKS endpoint."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks: JWKSCache,
        leeway_seconds: int = 30,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._jwks = jwks
        self._leeway_seconds = leeway_seconds

    async def verify(self, token: str) -> TokenClaims:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise TokenVerificationError("malformed token") from exc

        if header.get("alg") != "RS256":
            raise TokenVerificationError("unsupported algorithm")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenVerificationError("missing key id")

        signing_key = await self._jwks.get_key(kid)
        if signing_key is None:
            raise TokenVerificationError("unknown signing key")

        try:
            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway_seconds,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise TokenVerificationError("invalid token") from exc

        return claims_from_payload(payload)


class TestTokenVerifier:
    """HS256 verifier used only when APP_ENV=test and AUTH_TEST_MODE=true."""

    def __init__(
        self,
        *,
        secret: str,
        issuer: str,
        audience: str,
        leeway_seconds: int = 30,
    ) -> None:
        self._secret = secret
        self._issuer = issuer
        self._audience = audience
        self._leeway_seconds = leeway_seconds

    async def verify(self, token: str) -> TokenClaims:
        try:
            payload = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway_seconds,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise TokenVerificationError("invalid test token") from exc

        return claims_from_payload(payload)


class UnconfiguredTokenVerifier:
    """Fail closed when Auth0 settings are absent in local development."""

    async def verify(self, token: str) -> TokenClaims:
        raise AuthConfigurationError("Auth0 is not configured")

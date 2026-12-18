"""Cached, asynchronous Auth0 JWKS retrieval."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import jwt

from app.auth.tokens import JWKSUnavailableError

logger = logging.getLogger(__name__)

FetchKeys = Callable[[], Awaitable[list[dict[str, Any]]]]


class JWKSCache:
    """Cache Auth0 signing keys and refresh on rotation or cache expiry.

    Unknown key IDs trigger at most one refresh per ``min_refresh_seconds`` so
    an attacker cannot force an outbound request for every bogus token.
    """

    def __init__(
        self,
        url: str,
        *,
        ttl_seconds: int = 3600,
        min_refresh_seconds: int = 30,
        timeout_seconds: float = 5.0,
        fetch_keys: FetchKeys | None = None,
    ) -> None:
        if ttl_seconds <= 0 or min_refresh_seconds < 0:
            raise ValueError("invalid JWKS cache configuration")
        self._url = url
        self._ttl_seconds = ttl_seconds
        self._min_refresh_seconds = min_refresh_seconds
        self._timeout_seconds = timeout_seconds
        self._fetch_keys = fetch_keys or self._fetch_from_url
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = 0.0
        self._last_attempt_at = 0.0
        self._lock = asyncio.Lock()

    async def get_key(self, kid: str) -> jwt.PyJWK | None:
        """Return the signing key for ``kid``, refreshing if necessary."""

        if not kid:
            return None

        async with self._lock:
            now = time.monotonic()
            fresh = self._keys and now - self._fetched_at < self._ttl_seconds
            recently_attempted = (
                self._last_attempt_at > 0
                and now - self._last_attempt_at < self._min_refresh_seconds
            )

            if fresh:
                key = self._keys.get(kid)
                if key is not None or recently_attempted:
                    return key

            if recently_attempted:
                # Serve a still-cached key during a brief outage, but do not
                # hammer the JWKS endpoint or fail open for an unknown key.
                key = self._keys.get(kid)
                if key is not None:
                    return key
                if not self._keys:
                    raise JWKSUnavailableError("JWKS refresh is rate-limited")
                return None

            await self._refresh()
            return self._keys.get(kid)

    async def _refresh(self) -> None:
        self._last_attempt_at = time.monotonic()
        try:
            raw_keys = await self._fetch_keys()
            keys = self._parse_keys(raw_keys)
        except JWKSUnavailableError:
            raise
        except Exception as exc:
            logger.warning("JWKS refresh failed", extra={"error_type": type(exc).__name__})
            raise JWKSUnavailableError("JWKS refresh failed") from None

        if not keys:
            logger.warning("JWKS refresh returned no usable keys")
            raise JWKSUnavailableError("JWKS refresh returned no usable keys")

        self._keys = keys
        self._fetched_at = time.monotonic()

    async def _fetch_from_url(self) -> list[dict[str, Any]]:
        async with httpx2.AsyncClient(timeout=self._timeout_seconds) as client:
            response = await client.get(self._url, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()

        if not isinstance(payload, dict):
            raise JWKSUnavailableError("invalid JWKS response")
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list):
            raise JWKSUnavailableError("invalid JWKS response")
        return [key for key in raw_keys if isinstance(key, dict)]

    @staticmethod
    def _parse_keys(raw_keys: list[dict[str, Any]]) -> dict[str, jwt.PyJWK]:
        keys: dict[str, jwt.PyJWK] = {}
        for raw in raw_keys:
            if raw.get("kty") != "RSA":
                continue
            if raw.get("use") not in (None, "sig"):
                continue
            if raw.get("alg") not in (None, "RS256"):
                continue
            kid = raw.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            try:
                keys[kid] = jwt.PyJWK(raw, algorithm="RS256")
            except (jwt.PyJWTError, ValueError):
                continue
        return keys

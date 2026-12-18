"""Plaid webhook signature verification and event handling.

Raw webhook bodies are verified before parsing and are never logged or stored.
Duplicate deliveries are deduplicated by the SHA-256 of the raw body.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Literal

import jwt
from fastapi import Depends

from app.core.errors import AppError
from app.models.plaid_item import PlaidItemStatus
from app.services.plaid_deps import get_plaid_gateway, get_plaid_store
from app.services.plaid_sdk import PlaidGateway
from app.services.plaid_store import PlaidStore
from app.services.spending_cache import SpendingCache
from app.services.spending_service import get_spending_cache

logger = logging.getLogger(__name__)

MAX_WEBHOOK_BODY_BYTES = 64 * 1024
MAX_VERIFICATION_HEADER_BYTES = 8 * 1024

FetchWebhookKey = Callable[[str], Awaitable[dict[str, Any]]]
WebhookResult = Literal["processed", "ignored", "duplicate"]


class WebhookVerificationError(Exception):
    """Raised for any Plaid webhook verification failure."""


@dataclass(frozen=True)
class VerifiedWebhook:
    claims: dict[str, Any]
    payload_sha256: str


def _parse_webhook_key(raw: object, key_id: str) -> jwt.PyJWK | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("kty") != "EC" or raw.get("crv") != "P-256":
        return None
    if raw.get("kid") != key_id:
        return None
    if raw.get("alg") not in (None, "ES256"):
        return None
    if raw.get("use") not in (None, "sig"):
        return None
    if not isinstance(raw.get("x"), str) or not isinstance(raw.get("y"), str):
        return None
    try:
        return jwt.PyJWK(raw, algorithm="ES256")
    except (jwt.PyJWTError, ValueError, KeyError, TypeError):
        return None


class WebhookKeyCache:
    """Cache Plaid webhook verification keys by ``kid`` with a fetch throttle."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 3600.0,
        min_fetch_interval_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._min_fetch_interval_seconds = min_fetch_interval_seconds
        self._clock = clock
        self._keys: dict[str, tuple[jwt.PyJWK, float]] = {}
        self._last_fetch: float | None = None
        self._lock = asyncio.Lock()

    async def get_key(self, key_id: str, fetch: FetchWebhookKey) -> jwt.PyJWK | None:
        if not key_id:
            return None
        async with self._lock:
            now = self._clock()
            cached = self._keys.get(key_id)
            if cached is not None and now - cached[1] < self._ttl_seconds:
                return cached[0]
            if (
                self._last_fetch is not None
                and now - self._last_fetch < self._min_fetch_interval_seconds
            ):
                return None
            self._last_fetch = now
            try:
                raw = await fetch(key_id)
            except Exception as exc:
                logger.warning(
                    "Plaid webhook key fetch failed",
                    extra={"error_type": type(exc).__name__},
                )
                return None
            key = _parse_webhook_key(raw, key_id)
            if key is None:
                logger.warning("Plaid webhook key response was unusable")
                return None
            self._keys[key_id] = (key, now)
            return key


class WebhookVerifier:
    """Verify the ``Plaid-Verification`` ES256 JWT and body digest."""

    def __init__(
        self,
        key_cache: WebhookKeyCache,
        *,
        fetch_key: FetchWebhookKey,
        max_age_seconds: int = 300,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key_cache = key_cache
        self._fetch_key = fetch_key
        self._max_age_seconds = max_age_seconds
        self._clock = clock

    async def verify(self, raw_body: bytes, verification_header: str) -> VerifiedWebhook:
        if not verification_header:
            raise WebhookVerificationError("missing verification header")
        if len(verification_header) > MAX_VERIFICATION_HEADER_BYTES:
            raise WebhookVerificationError("verification header too large")
        token = verification_header.strip()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise WebhookVerificationError("malformed token") from None
        if header.get("alg") != "ES256":
            raise WebhookVerificationError("unsupported algorithm")
        key_id = header.get("kid")
        if not isinstance(key_id, str) or not key_id:
            raise WebhookVerificationError("missing key id")

        key = await self._key_cache.get_key(key_id, self._fetch_key)
        if key is None:
            raise WebhookVerificationError("unknown verification key")

        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["ES256"],
                options={
                    "require": ["iat", "request_body_sha256"],
                    "verify_aud": False,
                    "verify_iss": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                },
            )
        except jwt.PyJWTError:
            raise WebhookVerificationError("invalid signature") from None
        if not isinstance(claims, dict):
            raise WebhookVerificationError("invalid claims")

        issued_at = claims.get("iat")
        if isinstance(issued_at, bool) or not isinstance(issued_at, (int, float)):
            raise WebhookVerificationError("invalid issued-at")
        if abs(self._clock() - float(issued_at)) > self._max_age_seconds:
            raise WebhookVerificationError("stale webhook")

        claimed_hash = claims.get("request_body_sha256")
        if not isinstance(claimed_hash, str) or not claimed_hash:
            raise WebhookVerificationError("missing body hash")
        expected_hash = hashlib.sha256(raw_body).hexdigest()
        if not hmac.compare_digest(claimed_hash.lower(), expected_hash):
            raise WebhookVerificationError("body hash mismatch")

        return VerifiedWebhook(claims=claims, payload_sha256=expected_hash)


def _parse_payload(raw_body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, ValueError):
        raise AppError(400, "validation_error", "Invalid webhook payload.") from None
    if not isinstance(payload, dict):
        raise AppError(400, "validation_error", "Invalid webhook payload.")
    return payload


def _string_field(payload: dict[str, Any], name: str) -> str:
    value = payload.get(name)
    return value if isinstance(value, str) else ""


def _desired_item_status(
    webhook_type: str,
    webhook_code: str,
    payload: dict[str, Any],
) -> PlaidItemStatus | None:
    if webhook_type != "ITEM":
        return None
    if webhook_code == "ERROR":
        error = payload.get("error")
        if isinstance(error, dict):
            error_code = error.get("error_code")
        else:
            error_code = payload.get("error_code")
        if error_code == "ITEM_LOGIN_REQUIRED":
            return PlaidItemStatus.login_required
        return PlaidItemStatus.error
    if webhook_code == "PENDING_EXPIRATION":
        # The user must re-authenticate with update mode before expiry.
        return PlaidItemStatus.login_required
    if webhook_code == "USER_PERMISSION_REVOKED":
        return PlaidItemStatus.revoked
    return None


class PlaidWebhookService:
    def __init__(
        self,
        *,
        verifier: WebhookVerifier,
        store: PlaidStore,
        cache: SpendingCache | None = None,
    ) -> None:
        self._verifier = verifier
        self._store = store
        self._cache = cache

    async def process(self, raw_body: bytes, verification_header: str | None) -> WebhookResult:
        if len(raw_body) > MAX_WEBHOOK_BODY_BYTES:
            raise AppError(413, "payload_too_large", "Webhook payload is too large.")
        if not verification_header:
            raise _invalid_signature()
        try:
            verified = await self._verifier.verify(raw_body, verification_header)
        except WebhookVerificationError:
            logger.warning("Plaid webhook rejected")
            raise _invalid_signature() from None

        payload = _parse_payload(raw_body)
        webhook_type = _string_field(payload, "webhook_type")
        webhook_code = _string_field(payload, "webhook_code")
        plaid_item_id = _string_field(payload, "item_id") or None

        event_id = await self._store.claim_webhook(
            payload_sha256=verified.payload_sha256,
            plaid_item_id=plaid_item_id,
            webhook_type=webhook_type,
            webhook_code=webhook_code,
        )
        if event_id is None:
            return "duplicate"

        try:
            status = await self._apply_webhook(
                webhook_type=webhook_type,
                webhook_code=webhook_code,
                plaid_item_id=plaid_item_id,
                payload=payload,
            )
            await self._store.finalize_webhook(event_id, status)
            return status
        except Exception:
            # Release the claim so a provider retry can process the event
            # instead of being rejected as a duplicate.
            try:
                await self._store.release_webhook(event_id)
            except Exception:
                logger.warning("Plaid webhook claim could not be released")
            raise

    async def _apply_webhook(
        self,
        *,
        webhook_type: str,
        webhook_code: str,
        plaid_item_id: str | None,
        payload: dict[str, Any],
    ) -> WebhookResult:
        if (
            webhook_type == "TRANSACTIONS"
            and webhook_code in {"SYNC_UPDATES_AVAILABLE", "DEFAULT_UPDATE"}
        ) or (
            webhook_type == "RECURRING_TRANSACTIONS"
            and webhook_code == "RECURRING_TRANSACTIONS_UPDATE"
        ):
            if self._cache is not None and plaid_item_id is not None:
                user_id = await self._store.get_user_id_by_plaid_item_id(plaid_item_id)
                if user_id is not None:
                    if webhook_type == "TRANSACTIONS":
                        self._cache.invalidate_summary(user_id)
                    else:
                        self._cache.invalidate_recurring(user_id)
            return "processed"

        desired = _desired_item_status(webhook_type, webhook_code, payload)
        if desired is not None and plaid_item_id is not None:
            updated = await self._store.update_status_by_plaid_item_id(
                plaid_item_id,
                desired,
            )
            return "processed" if updated else "ignored"
        return "ignored"


def _invalid_signature() -> AppError:
    return AppError(401, "unauthorized", "Invalid webhook signature.")


@lru_cache
def get_webhook_key_cache() -> WebhookKeyCache:
    return WebhookKeyCache()


async def get_plaid_webhook_service(
    store: Annotated[PlaidStore, Depends(get_plaid_store)],
    gateway: Annotated[PlaidGateway, Depends(get_plaid_gateway)],
    cache: Annotated[SpendingCache, Depends(get_spending_cache)],
) -> PlaidWebhookService:
    verifier = WebhookVerifier(
        get_webhook_key_cache(),
        fetch_key=gateway.get_webhook_verification_key,
    )
    return PlaidWebhookService(verifier=verifier, store=store, cache=cache)

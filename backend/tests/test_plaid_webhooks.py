import asyncio
import dataclasses
import hashlib
import json
import logging
import time
import uuid

import pytest
from app.core.crypto import TokenCipher
from app.models.plaid_item import PlaidItemStatus
from app.services.plaid_sdk import PlaidGatewayError
from app.services.plaid_store import NewPlaidItem
from app.services.plaid_webhooks import (
    MAX_VERIFICATION_HEADER_BYTES,
    MAX_WEBHOOK_BODY_BYTES,
    PlaidWebhookService,
    WebhookKeyCache,
    WebhookVerificationError,
    WebhookVerifier,
)
from fastapi.testclient import TestClient

from tests.auth_helpers import InMemoryUserStore, auth_header
from tests.plaid_helpers import (
    TEST_ACCESS_TOKEN,
    TEST_PLAID_ITEM_ID,
    TEST_PUBLIC_TOKEN,
    FakePlaidGateway,
    InMemoryPlaidStore,
    WebhookSigner,
    encrypt_for_test,
)

FIXED_TIME = 1_800_000_000.0


def _verifier(signer: WebhookSigner, *, clock=lambda: FIXED_TIME) -> WebhookVerifier:
    async def fetch_key(key_id: str) -> dict:
        assert key_id == signer.kid
        return signer.jwk

    cache = WebhookKeyCache(min_fetch_interval_seconds=0.0)
    return WebhookVerifier(cache, fetch_key=fetch_key, max_age_seconds=300, clock=clock)


async def test_valid_webhook_signature_and_body_hash_verify() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b'{"webhook_type":"ITEM","webhook_code":"ERROR","item_id":"item-1"}'
    token = signer.sign(body, iat=int(FIXED_TIME))

    verified = await verifier.verify(body, token)

    assert verified.payload_sha256 == hashlib.sha256(body).hexdigest()
    assert verified.claims["iat"] == int(FIXED_TIME)


async def test_webhook_signed_by_wrong_key_fails_verification() -> None:
    signer = WebhookSigner.generate()
    attacker = WebhookSigner.generate(kid=signer.kid)
    verifier = _verifier(signer)
    body = b'{"webhook_type":"ITEM"}'
    token = attacker.sign(body, iat=int(FIXED_TIME), private_key=attacker.private_key)

    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, token)


async def test_webhook_body_tampering_fails_verification() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b'{"webhook_type":"ITEM","webhook_code":"ERROR"}'
    token = signer.sign(body, iat=int(FIXED_TIME))

    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body + b" ", token)


@pytest.mark.parametrize("delta", [-301, 301, -3600])
async def test_webhook_iat_must_be_within_five_minutes(delta: int) -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b'{"webhook_type":"ITEM"}'
    token = signer.sign(body, iat=int(FIXED_TIME) + delta)

    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, token)


async def test_webhook_iat_at_boundary_is_allowed() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b'{"webhook_type":"ITEM"}'
    token = signer.sign(body, iat=int(FIXED_TIME) - 300)

    verified = await verifier.verify(body, token)
    assert verified.payload_sha256 == hashlib.sha256(body).hexdigest()


async def test_webhook_rejects_bad_claims() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b"{}"
    body_hash = hashlib.sha256(body).hexdigest()
    bad_claim_sets = [
        {},
        {"iat": int(FIXED_TIME)},
        {"request_body_sha256": body_hash},
        {"iat": "not-a-number", "request_body_sha256": body_hash},
        {"iat": True, "request_body_sha256": body_hash},
        {"iat": int(FIXED_TIME), "request_body_sha256": 123},
        {"iat": int(FIXED_TIME), "request_body_sha256": "0" * 64},
    ]
    for claims in bad_claim_sets:
        token = signer.sign(body, claims=claims)
        with pytest.raises(WebhookVerificationError):
            await verifier.verify(body, token)


async def test_webhook_rejects_non_es256_algorithm_and_missing_headers() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    body = b"{}"

    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, "")
    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, "not-a-jwt")
    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, signer.sign(body, key_id=""))

    import jwt as pyjwt

    hs_token = pyjwt.encode(
        {
            "iat": int(FIXED_TIME),
            "request_body_sha256": hashlib.sha256(body).hexdigest(),
        },
        "symmetric-secret-that-is-long-enough-for-hs256",
        algorithm="HS256",
        headers={"kid": signer.kid},
    )
    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, hs_token)


async def test_webhook_key_fetch_failure_and_unusable_key_rejected() -> None:
    signer = WebhookSigner.generate()
    body = b"{}"
    token = signer.sign(body, iat=int(FIXED_TIME))

    async def failing_fetch(key_id: str) -> dict:
        raise PlaidGatewayError("connection_error")

    verifier = WebhookVerifier(
        WebhookKeyCache(min_fetch_interval_seconds=0.0),
        fetch_key=failing_fetch,
        clock=lambda: FIXED_TIME,
    )
    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, token)

    async def wrong_key_fetch(key_id: str) -> dict:
        return {**signer.jwk, "kid": "different-kid"}

    verifier = WebhookVerifier(
        WebhookKeyCache(min_fetch_interval_seconds=0.0),
        fetch_key=wrong_key_fetch,
        clock=lambda: FIXED_TIME,
    )
    with pytest.raises(WebhookVerificationError):
        await verifier.verify(body, token)


async def test_webhook_key_cache_reuses_fetched_key() -> None:
    signer = WebhookSigner.generate()
    fetch_count = 0

    async def fetch_key(key_id: str) -> dict:
        nonlocal fetch_count
        fetch_count += 1
        return signer.jwk

    cache = WebhookKeyCache(min_fetch_interval_seconds=0.0)
    body = b"{}"
    verifier = WebhookVerifier(cache, fetch_key=fetch_key, clock=lambda: FIXED_TIME)
    token = signer.sign(body, iat=int(FIXED_TIME))

    await verifier.verify(body, token)
    await verifier.verify(body, token)

    assert fetch_count == 1


def _create_connection(
    client: TestClient,
    store: InMemoryPlaidStore,
    cipher: TokenCipher,
    user_store: InMemoryUserStore,
) -> uuid.UUID:
    response = client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=auth_header(sub="auth0|alice", scopes=("read:spending", "write:connections")),
    )
    assert response.status_code == 200, response.text
    item_id = uuid.UUID(response.json()["item_id"])
    user = user_store.users["auth0|alice"]
    assert store.items[item_id].user_id == user.id
    assert TEST_ACCESS_TOKEN.encode() not in store.items[item_id].token.ciphertext
    return item_id


def _signed_post(
    client: TestClient,
    signer: WebhookSigner,
    gateway: FakePlaidGateway,
    payload: dict,
    *,
    iat: int | None = None,
) -> object:
    gateway.webhook_key = signer.jwk
    body = json.dumps(payload, separators=(",", ":")).encode()
    token = signer.sign(body, iat=int(time.time()) if iat is None else iat)
    return client.post(
        "/v1/webhooks/plaid",
        content=body,
        headers={"Plaid-Verification": token, "Content-Type": "application/json"},
    )


def test_valid_item_login_required_webhook_updates_status(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    token_cipher: TokenCipher,
    user_store: InMemoryUserStore,
) -> None:
    item_id = _create_connection(plaid_client, plaid_store, token_cipher, user_store)
    signer = WebhookSigner.generate()
    payload = {
        "webhook_type": "ITEM",
        "webhook_code": "ERROR",
        "item_id": TEST_PLAID_ITEM_ID,
        "error": {"error_code": "ITEM_LOGIN_REQUIRED"},
    }

    response = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert response.status_code == 200
    assert response.json() == {"status": "processed"}
    assert plaid_store.items[item_id].status == PlaidItemStatus.login_required
    assert len(plaid_store.events) == 1
    event = next(iter(plaid_store.events.values()))
    assert event["status"] == "processed"
    assert event["processed_at"] is not None
    assert event["webhook_type"] == "ITEM"
    assert event["webhook_code"] == "ERROR"
    assert event["plaid_item_id"] == TEST_PLAID_ITEM_ID


@pytest.mark.parametrize(
    ("webhook_code", "extra", "expected_status"),
    [
        ("ERROR", {"error": {"error_code": "INSTITUTION_DOWN"}}, PlaidItemStatus.error),
        ("PENDING_EXPIRATION", {}, PlaidItemStatus.login_required),
        ("USER_PERMISSION_REVOKED", {}, PlaidItemStatus.revoked),
    ],
)
def test_item_webhooks_map_to_expected_status(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    token_cipher: TokenCipher,
    user_store: InMemoryUserStore,
    webhook_code: str,
    extra: dict,
    expected_status: PlaidItemStatus,
) -> None:
    item_id = _create_connection(plaid_client, plaid_store, token_cipher, user_store)
    signer = WebhookSigner.generate()
    payload = {
        "webhook_type": "ITEM",
        "webhook_code": webhook_code,
        "item_id": TEST_PLAID_ITEM_ID,
        **extra,
    }

    response = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert response.status_code == 200
    assert response.json() == {"status": "processed"}
    assert plaid_store.items[item_id].status == expected_status


@pytest.mark.parametrize(
    ("webhook_type", "webhook_code", "expected"),
    [
        ("TRANSACTIONS", "SYNC_UPDATES_AVAILABLE", "processed"),
        ("TRANSACTIONS", "DEFAULT_UPDATE", "processed"),
        ("RECURRING_TRANSACTIONS", "RECURRING_TRANSACTIONS_UPDATE", "processed"),
        ("ITEM", "WEBHOOK_UPDATE_ACKNOWLEDGED", "ignored"),
        ("UNKNOWN", "SOMETHING", "ignored"),
    ],
)
def test_non_status_webhooks_are_acknowledged(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    token_cipher: TokenCipher,
    user_store: InMemoryUserStore,
    webhook_type: str,
    webhook_code: str,
    expected: str,
) -> None:
    item_id = _create_connection(plaid_client, plaid_store, token_cipher, user_store)
    signer = WebhookSigner.generate()
    payload = {
        "webhook_type": webhook_type,
        "webhook_code": webhook_code,
        "item_id": TEST_PLAID_ITEM_ID,
    }

    response = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert response.status_code == 200
    assert response.json() == {"status": expected}
    assert plaid_store.items[item_id].status == PlaidItemStatus.active
    assert len(plaid_store.events) == 1
    assert next(iter(plaid_store.events.values()))["status"] == expected


def test_item_webhook_for_unknown_item_is_ignored(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
) -> None:
    signer = WebhookSigner.generate()
    payload = {
        "webhook_type": "ITEM",
        "webhook_code": "ERROR",
        "item_id": "item-unknown",
        "error": {"error_code": "ITEM_LOGIN_REQUIRED"},
    }

    response = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
    assert next(iter(plaid_store.events.values()))["status"] == "ignored"


def test_duplicate_webhook_is_idempotent(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    token_cipher: TokenCipher,
    user_store: InMemoryUserStore,
) -> None:
    item_id = _create_connection(plaid_client, plaid_store, token_cipher, user_store)
    signer = WebhookSigner.generate()
    payload = {
        "webhook_type": "ITEM",
        "webhook_code": "ERROR",
        "item_id": TEST_PLAID_ITEM_ID,
        "error": {"error_code": "ITEM_LOGIN_REQUIRED"},
    }
    first = _signed_post(plaid_client, signer, plaid_gateway, payload)
    assert first.status_code == 200
    assert first.json() == {"status": "processed"}
    # Reset status to prove a duplicate delivery performs no work.
    plaid_store.items[item_id] = dataclasses.replace(
        plaid_store.items[item_id], status=PlaidItemStatus.active
    )

    second = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert second.status_code == 200
    assert second.json() == {"status": "duplicate"}
    assert len(plaid_store.events) == 1
    assert plaid_store.items[item_id].status == PlaidItemStatus.active


def test_bad_webhook_signature_returns_401_without_storing_event(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    caplog: pytest.LogCaptureFixture,
) -> None:
    signer = WebhookSigner.generate()
    attacker = WebhookSigner.generate(kid=signer.kid)
    plaid_gateway.webhook_key = signer.jwk
    body = json.dumps(
        {
            "webhook_type": "ITEM",
            "webhook_code": "ERROR",
            "item_id": TEST_PLAID_ITEM_ID,
            "secret_marker": "must-not-be-logged",
        }
    ).encode()
    token = attacker.sign(body, iat=int(time.time()))

    with caplog.at_level(logging.DEBUG):
        response = plaid_client.post(
            "/v1/webhooks/plaid",
            content=body,
            headers={"Plaid-Verification": token},
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.headers["Cache-Control"] == "no-store"
    assert plaid_store.events == {}
    assert "must-not-be-logged" not in response.text
    assert "must-not-be-logged" not in caplog.text
    assert token not in caplog.text
    assert token not in response.text


def test_oversized_webhook_body_returns_413_without_storing_event(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
) -> None:
    response = plaid_client.post(
        "/v1/webhooks/plaid",
        content=b"x" * (MAX_WEBHOOK_BODY_BYTES + 1),
        headers={"Plaid-Verification": "not-a-jwt"},
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["Cache-Control"] == "no-store"
    assert plaid_store.events == {}


def test_oversized_verification_header_returns_401(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
) -> None:
    response = plaid_client.post(
        "/v1/webhooks/plaid",
        content=b'{"webhook_type":"ITEM"}',
        headers={"Plaid-Verification": "x" * (MAX_VERIFICATION_HEADER_BYTES + 1)},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert plaid_store.events == {}


async def test_failed_webhook_processing_releases_claim_for_retry() -> None:
    signer = WebhookSigner.generate()
    verifier = _verifier(signer)
    store = InMemoryPlaidStore()
    service = PlaidWebhookService(verifier=verifier, store=store)
    body = json.dumps(
        {
            "webhook_type": "ITEM",
            "webhook_code": "ERROR",
            "item_id": "item-sandbox-flaky",
            "error": {"error_code": "ITEM_LOGIN_REQUIRED"},
        }
    ).encode()
    token = signer.sign(body, iat=int(FIXED_TIME))
    attempts = 0

    async def flaky_update(plaid_item_id: str, status: PlaidItemStatus) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary datastore failure")
        return True

    store.update_status_by_plaid_item_id = flaky_update  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        await service.process(body, token)
    assert store.events == {}

    result = await service.process(body, token)

    assert result == "processed"
    assert len(store.events) == 1


def test_missing_webhook_header_returns_401(plaid_client: TestClient) -> None:
    response = plaid_client.post(
        "/v1/webhooks/plaid",
        content=b'{"webhook_type":"ITEM"}',
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_stale_webhook_signature_returns_401(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
) -> None:
    signer = WebhookSigner.generate()
    payload = {"webhook_type": "TRANSACTIONS", "webhook_code": "DEFAULT_UPDATE"}

    response = _signed_post(
        plaid_client,
        signer,
        plaid_gateway,
        payload,
        iat=int(time.time()) - 301,
    )

    assert response.status_code == 401
    assert plaid_store.events == {}


def test_tampered_webhook_body_returns_401(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
) -> None:
    signer = WebhookSigner.generate()
    plaid_gateway.webhook_key = signer.jwk
    signed_body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"DEFAULT_UPDATE"}'
    token = signer.sign(signed_body, iat=int(time.time()))

    response = plaid_client.post(
        "/v1/webhooks/plaid",
        content=signed_body + b" ",
        headers={"Plaid-Verification": token},
    )

    assert response.status_code == 401
    assert plaid_store.events == {}


def test_webhook_key_fetch_error_returns_401(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
) -> None:
    signer = WebhookSigner.generate()
    plaid_gateway.webhook_key = signer.jwk
    plaid_gateway.errors["get_webhook_verification_key"] = PlaidGatewayError("connection_error")
    payload = {"webhook_type": "TRANSACTIONS", "webhook_code": "DEFAULT_UPDATE"}

    response = _signed_post(plaid_client, signer, plaid_gateway, payload)

    assert response.status_code == 401
    assert plaid_store.events == {}


def test_valid_signature_with_malformed_json_returns_400(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
) -> None:
    signer = WebhookSigner.generate()
    plaid_gateway.webhook_key = signer.jwk
    body = b"not-json"
    token = signer.sign(body, iat=int(time.time()))

    response = plaid_client.post(
        "/v1/webhooks/plaid",
        content=body,
        headers={"Plaid-Verification": token},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"
    assert plaid_store.events == {}


def test_webhook_key_cache_does_not_hammer_plaid() -> None:
    signer = WebhookSigner.generate()
    fetch_count = 0

    async def fetch_key(key_id: str) -> dict:
        nonlocal fetch_count
        fetch_count += 1
        return signer.jwk

    cache = WebhookKeyCache(min_fetch_interval_seconds=60.0, clock=lambda: 100.0)
    # First fetch succeeds; a different unknown kid within the interval is
    # throttled rather than triggering another outbound call.

    async def scenario() -> None:
        first = await cache.get_key(signer.kid, fetch_key)
        second = await cache.get_key("unknown-kid", fetch_key)
        assert first is not None
        assert second is None

    asyncio.run(scenario())
    assert fetch_count == 1


def test_store_records_only_encrypted_material() -> None:
    cipher = TokenCipher.from_base64("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    token = encrypt_for_test(cipher=cipher, user_id=uuid.uuid4())
    item = NewPlaidItem(
        user_id=uuid.uuid4(),
        plaid_item_id=TEST_PLAID_ITEM_ID,
        institution_id="ins_109508",
        token=token,
    )
    assert TEST_ACCESS_TOKEN not in repr(item)
    assert token.ciphertext.hex() not in repr(token)
    assert not hasattr(item, "access_token")

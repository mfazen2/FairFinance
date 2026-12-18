"""Test doubles and signing helpers for Plaid Phase 2 tests."""

import base64
import hashlib
import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import jwt
from app.core.crypto import EncryptedToken
from app.models.plaid_item import PlaidItemStatus
from app.services.plaid_sdk import (
    ExchangeResult,
    LinkTokenResult,
    RecurringStream,
    TransactionSyncResult,
)
from app.services.plaid_store import (
    NewPlaidItem,
    PlaidItemAlreadyExistsError,
    PlaidItemRecord,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

TEST_INSTITUTION_ID = "ins_109508"
TEST_INSTITUTION_NAME = "First Platypus Bank"
TEST_PLAID_ITEM_ID = "item-sandbox-test-item-id"
TEST_ACCESS_TOKEN = "access-sandbox-test-secret-token"
TEST_PUBLIC_TOKEN = "public-sandbox-test-public-token"
TEST_LINK_TOKEN = "link-sandbox-test-link-token"
TEST_TOKEN_KEY = base64.b64encode(bytes(range(32))).decode()


class FakePlaidGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.errors: dict[str, Exception] = {}
        self.link_token_result = LinkTokenResult(
            link_token=TEST_LINK_TOKEN,
            expiration=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        )
        self.exchange_result = ExchangeResult(
            access_token=TEST_ACCESS_TOKEN,
            plaid_item_id=TEST_PLAID_ITEM_ID,
        )
        self.institution_id = TEST_INSTITUTION_ID
        self.institution_name = TEST_INSTITUTION_NAME
        self.webhook_key: dict[str, Any] = {}
        self.exchange_results: dict[str, ExchangeResult] = {}
        self.sync_results: dict[str, TransactionSyncResult] = {}
        self.recurring_results: dict[str, tuple[RecurringStream, ...]] = {}
        self.item_errors: dict[tuple[str, str], Exception] = {}

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))

    def _raise_if_configured_error(self, name: str) -> None:
        error = self.errors.get(name)
        if error is not None:
            raise error

    def _raise_if_item_error(self, name: str, access_token: str) -> None:
        error = self.item_errors.get((name, access_token))
        if error is not None:
            raise error

    def call_names(self) -> list[str]:
        return [name for name, _ in self.calls]

    async def create_link_token(
        self,
        *,
        client_user_id: str,
        mode: str,
        access_token: str | None,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
    ) -> LinkTokenResult:
        self._record(
            "create_link_token",
            client_user_id=client_user_id,
            mode=mode,
            access_token=access_token,
            client_name=client_name,
            webhook_url=webhook_url,
            redirect_uri=redirect_uri,
        )
        self._raise_if_configured_error("create_link_token")
        return self.link_token_result

    async def exchange_public_token(self, public_token: str) -> ExchangeResult:
        self._record("exchange_public_token", public_token=public_token)
        self._raise_if_configured_error("exchange_public_token")
        if public_token == "public-token-duplicate":
            return ExchangeResult(
                access_token="access-sandbox-duplicate-token",
                plaid_item_id=TEST_PLAID_ITEM_ID,
            )
        if public_token in self.exchange_results:
            return self.exchange_results[public_token]
        return self.exchange_result

    async def get_item_institution_id(self, access_token: str) -> str:
        self._record("get_item_institution_id", access_token=access_token)
        self._raise_if_configured_error("get_item_institution_id")
        return self.institution_id

    async def get_institution_name(self, institution_id: str) -> str:
        self._record("get_institution_name", institution_id=institution_id)
        self._raise_if_configured_error("get_institution_name")
        return self.institution_name

    async def remove_item(self, access_token: str) -> None:
        self._record("remove_item", access_token=access_token)
        self._raise_if_configured_error("remove_item")

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        self._record("get_webhook_verification_key", key_id=key_id)
        self._raise_if_configured_error("get_webhook_verification_key")
        return self.webhook_key

    async def sync_transactions(self, access_token: str) -> TransactionSyncResult:
        self._record("sync_transactions", access_token=access_token)
        self._raise_if_configured_error("sync_transactions")
        self._raise_if_item_error("sync_transactions", access_token)
        return self.sync_results.get(access_token, TransactionSyncResult(transactions=()))

    async def refresh_transactions(self, access_token: str) -> None:
        self._record("refresh_transactions", access_token=access_token)
        self._raise_if_configured_error("refresh_transactions")
        self._raise_if_item_error("refresh_transactions", access_token)

    async def get_recurring_transactions(self, access_token: str) -> tuple[RecurringStream, ...]:
        self._record("get_recurring_transactions", access_token=access_token)
        self._raise_if_configured_error("get_recurring_transactions")
        self._raise_if_item_error("get_recurring_transactions", access_token)
        return self.recurring_results.get(access_token, ())


class InMemoryPlaidStore:
    def __init__(self) -> None:
        self.items: dict[uuid.UUID, PlaidItemRecord] = {}
        self.events: dict[str, dict[str, Any]] = {}

    async def create(self, item: NewPlaidItem) -> PlaidItemRecord:
        if any(record.plaid_item_id == item.plaid_item_id for record in self.items.values()):
            raise PlaidItemAlreadyExistsError
        record = PlaidItemRecord(
            id=uuid.uuid4(),
            user_id=item.user_id,
            plaid_item_id=item.plaid_item_id,
            institution_id=item.institution_id,
            token=item.token,
            status=PlaidItemStatus.active,
            last_synced_at=None,
            created_at=datetime.now(UTC),
        )
        self.items[record.id] = record
        return record

    async def list_for_user(self, user_id: uuid.UUID) -> list[PlaidItemRecord]:
        return sorted(
            (record for record in self.items.values() if record.user_id == user_id),
            key=lambda record: (record.created_at, str(record.id)),
        )

    async def get_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> PlaidItemRecord | None:
        record = self.items.get(item_id)
        if record is None or record.user_id != user_id:
            return None
        return record

    async def delete_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        record = self.items.get(item_id)
        if record is None or record.user_id != user_id:
            return False
        del self.items[item_id]
        return True

    async def update_status_by_plaid_item_id(
        self, plaid_item_id: str, status: PlaidItemStatus
    ) -> bool:
        for item_id, record in list(self.items.items()):
            if record.plaid_item_id == plaid_item_id:
                self.items[item_id] = replace(record, status=status)
                return True
        return False

    async def mark_synced(
        self,
        item_ids: list[uuid.UUID] | tuple[uuid.UUID, ...],
        *,
        user_id: uuid.UUID,
        synced_at: datetime,
    ) -> None:
        for item_id in item_ids:
            record = self.items.get(item_id)
            if record is not None and record.user_id == user_id:
                self.items[item_id] = replace(record, last_synced_at=synced_at)

    async def get_user_id_by_plaid_item_id(self, plaid_item_id: str) -> uuid.UUID | None:
        for record in self.items.values():
            if record.plaid_item_id == plaid_item_id:
                return record.user_id
        return None

    async def claim_webhook(
        self,
        *,
        payload_sha256: str,
        plaid_item_id: str | None,
        webhook_type: str,
        webhook_code: str,
    ) -> uuid.UUID | None:
        if payload_sha256 in self.events:
            return None
        event_id = uuid.uuid4()
        self.events[payload_sha256] = {
            "id": event_id,
            "plaid_item_id": plaid_item_id,
            "webhook_type": webhook_type,
            "webhook_code": webhook_code,
            "status": "failed",
            "processed_at": None,
        }
        return event_id

    async def finalize_webhook(self, event_id: uuid.UUID, status: str) -> None:
        for event in self.events.values():
            if event["id"] == event_id:
                event["status"] = status
                event["processed_at"] = datetime.now(UTC)
                return
        raise AssertionError("webhook event not found")

    async def release_webhook(self, event_id: uuid.UUID) -> None:
        for digest, event in list(self.events.items()):
            if event["id"] == event_id:
                del self.events[digest]
                return


def encrypt_for_test(
    *,
    cipher: Any,
    user_id: uuid.UUID,
    plaid_item_id: str = TEST_PLAID_ITEM_ID,
    access_token: str = TEST_ACCESS_TOKEN,
) -> EncryptedToken:
    from app.core.crypto import token_aad

    return cipher.encrypt(access_token, aad=token_aad(user_id, plaid_item_id))


def _b64url_uint(value: int) -> str:
    raw = value.to_bytes(32, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class WebhookSigner:
    private_key: ec.EllipticCurvePrivateKey
    kid: str
    jwk: dict[str, Any]

    @classmethod
    def generate(cls, kid: str | None = None) -> "WebhookSigner":
        key_id = kid or f"kid-{uuid.uuid4()}"
        private_key = ec.generate_private_key(ec.SECP256R1())
        public_numbers = private_key.public_key().public_numbers()
        jwk = {
            "kty": "EC",
            "crv": "P-256",
            "x": _b64url_uint(public_numbers.x),
            "y": _b64url_uint(public_numbers.y),
            "kid": key_id,
            "alg": "ES256",
            "use": "sig",
            "created_at": int(time.time()),
            "expired_at": None,
        }
        return cls(private_key=private_key, kid=key_id, jwk=jwk)

    def sign(
        self,
        body: bytes,
        *,
        iat: Any = None,
        claims: dict[str, Any] | None = None,
        private_key: ec.EllipticCurvePrivateKey | None = None,
        key_id: str | None = None,
        algorithm: str = "ES256",
    ) -> str:
        payload: dict[str, Any] = {
            "iat": int(time.time()) if iat is None else iat,
            "request_body_sha256": hashlib.sha256(body).hexdigest(),
        }
        if claims is not None:
            payload = claims
        key: Any = private_key if private_key is not None else self.private_key
        headers = {"kid": key_id if key_id is not None else self.kid}
        token: str = jwt.encode(payload, key, algorithm=algorithm, headers=headers)
        return token

    def private_key_pem(self) -> bytes:
        return self.private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

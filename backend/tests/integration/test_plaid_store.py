import dataclasses
import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from app.core.crypto import TokenCipher, TokenDecryptionError, token_aad
from app.db.session import async_session_factory, ping_database
from app.models.plaid_item import PlaidItem, PlaidItemStatus
from app.models.user import User
from app.models.webhook_event import WebhookEvent
from app.services.plaid_store import (
    NewPlaidItem,
    PlaidItemAlreadyExistsError,
    SqlAlchemyPlaidStore,
)
from app.services.users import SqlAlchemyUserStore
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.plaid_helpers import TEST_ACCESS_TOKEN, TEST_TOKEN_KEY

PLAID_ITEM_COLUMNS = {
    "id",
    "user_id",
    "plaid_item_id",
    "institution_id",
    "access_token_ct",
    "access_token_nonce",
    "token_key_version",
    "status",
    "last_synced_at",
    "created_at",
    "updated_at",
}
WEBHOOK_EVENT_COLUMNS = {
    "id",
    "plaid_item_id",
    "webhook_type",
    "webhook_code",
    "payload_sha256",
    "status",
    "received_at",
    "processed_at",
}


@pytest.fixture
async def session() -> AsyncSession:
    try:
        await ping_database()
    except Exception:
        pytest.skip("Postgres is not available")

    async with async_session_factory() as db_session:
        yield db_session


def _cipher() -> TokenCipher:
    return TokenCipher.from_base64(TEST_TOKEN_KEY, key_version=1)


async def _make_user(session: AsyncSession) -> tuple[uuid.UUID, str]:
    auth0_sub = f"auth0|plaid-test-{uuid.uuid4()}"
    user = await SqlAlchemyUserStore(session).get_or_create(auth0_sub)
    return user.id, auth0_sub


async def _cleanup(
    session: AsyncSession,
    *,
    auth0_subs: list[str],
    webhook_hashes: list[str] | None = None,
) -> None:
    await session.rollback()
    for auth0_sub in auth0_subs:
        user_id = await session.scalar(select(User.id).where(User.auth0_sub == auth0_sub))
        if user_id is not None:
            await session.execute(delete(PlaidItem).where(PlaidItem.user_id == user_id))
            await session.execute(delete(User).where(User.id == user_id))
    for payload_hash in webhook_hashes or []:
        await session.execute(
            delete(WebhookEvent).where(WebhookEvent.payload_sha256 == payload_hash)
        )
    await session.commit()


async def test_plaid_table_stores_only_encrypted_token_material() -> None:
    assert set(PlaidItem.__table__.columns.keys()) == PLAID_ITEM_COLUMNS
    assert set(WebhookEvent.__table__.columns.keys()) == WEBHOOK_EVENT_COLUMNS


async def test_encrypted_token_roundtrip_and_tamper_failure_in_postgres(
    session: AsyncSession,
) -> None:
    user_id, auth0_sub = await _make_user(session)
    cipher = _cipher()
    plaid_item_id = f"item-sandbox-{uuid.uuid4()}"
    store = SqlAlchemyPlaidStore(session)

    try:
        encrypted = cipher.encrypt(
            TEST_ACCESS_TOKEN,
            aad=token_aad(user_id, plaid_item_id),
        )
        record = await store.create(
            NewPlaidItem(
                user_id=user_id,
                plaid_item_id=plaid_item_id,
                institution_id="ins_109508",
                token=encrypted,
            )
        )

        assert record.id is not None
        assert record.user_id == user_id
        assert record.status == PlaidItemStatus.active
        assert record.created_at.tzinfo is not None

        # Inspect the raw persisted row through a fresh session.
        async with async_session_factory() as check_session:
            raw = (
                await check_session.execute(
                    select(
                        PlaidItem.access_token_ct,
                        PlaidItem.access_token_nonce,
                        PlaidItem.token_key_version,
                        PlaidItem.access_token_ct,
                    ).where(PlaidItem.id == record.id)
                )
            ).one()
        ciphertext, nonce, key_version, _ = raw
        ciphertext_bytes = bytes(ciphertext)
        assert TEST_ACCESS_TOKEN.encode() not in ciphertext_bytes
        assert len(bytes(nonce)) == 12
        assert key_version == 1

        fetched = await store.get_owned(record.id, user_id)
        assert fetched is not None
        assert TEST_ACCESS_TOKEN not in repr(fetched)
        assert (
            cipher.decrypt(fetched.token, aad=token_aad(user_id, plaid_item_id))
            == TEST_ACCESS_TOKEN
        )

        tampered = bytearray(fetched.token.ciphertext)
        tampered[0] ^= 0x01
        with pytest.raises(TokenDecryptionError):
            cipher.decrypt(
                dataclasses.replace(fetched.token, ciphertext=bytes(tampered)),
                aad=token_aad(user_id, plaid_item_id),
            )
        with pytest.raises(TokenDecryptionError):
            cipher.decrypt(fetched.token, aad=token_aad(user_id, "other-item"))
    finally:
        await _cleanup(session, auth0_subs=[auth0_sub])


async def test_plaid_item_store_enforces_ownership_and_uniqueness(
    session: AsyncSession,
) -> None:
    user_id, auth0_sub = await _make_user(session)
    other_user_id, other_sub = await _make_user(session)
    cipher = _cipher()
    plaid_item_id = f"item-sandbox-{uuid.uuid4()}"
    store = SqlAlchemyPlaidStore(session)

    try:
        token = cipher.encrypt(TEST_ACCESS_TOKEN, aad=token_aad(user_id, plaid_item_id))
        record = await store.create(
            NewPlaidItem(
                user_id=user_id,
                plaid_item_id=plaid_item_id,
                institution_id="ins_109508",
                token=token,
            )
        )

        assert await store.list_for_user(user_id) == [record]
        assert await store.list_for_user(other_user_id) == []
        assert await store.get_owned(record.id, other_user_id) is None
        assert await store.delete_owned(record.id, other_user_id) is False
        assert await store.get_owned(record.id, user_id) is not None

        with pytest.raises(PlaidItemAlreadyExistsError):
            await store.create(
                NewPlaidItem(
                    user_id=other_user_id,
                    plaid_item_id=plaid_item_id,
                    institution_id="ins_109508",
                    token=token,
                )
            )

        assert await store.list_for_user(user_id) == [record]
        assert await store.update_status_by_plaid_item_id(
            plaid_item_id, PlaidItemStatus.login_required
        )
        updated = await store.get_owned(record.id, user_id)
        assert updated is not None
        assert updated.status == PlaidItemStatus.login_required
        assert not await store.update_status_by_plaid_item_id(
            "item-does-not-exist", PlaidItemStatus.error
        )

        synced_at = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        await store.mark_synced([record.id], user_id=other_user_id, synced_at=synced_at)
        unchanged = await store.get_owned(record.id, user_id)
        assert unchanged is not None
        assert unchanged.last_synced_at is None
        await store.mark_synced([record.id], user_id=user_id, synced_at=synced_at)
        synced = await store.get_owned(record.id, user_id)
        assert synced is not None
        assert synced.last_synced_at == synced_at

        assert await store.delete_owned(record.id, user_id) is True
        assert await store.get_owned(record.id, user_id) is None
        assert await store.delete_owned(record.id, user_id) is False
    finally:
        await _cleanup(session, auth0_subs=[auth0_sub, other_sub])


async def test_deleting_user_cascades_plaid_items(session: AsyncSession) -> None:
    user_id, auth0_sub = await _make_user(session)
    cipher = _cipher()
    plaid_item_id = f"item-sandbox-{uuid.uuid4()}"
    store = SqlAlchemyPlaidStore(session)

    token = cipher.encrypt(TEST_ACCESS_TOKEN, aad=token_aad(user_id, plaid_item_id))
    await store.create(
        NewPlaidItem(
            user_id=user_id,
            plaid_item_id=plaid_item_id,
            institution_id="ins_109508",
            token=token,
        )
    )

    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()
    assert (await session.scalar(select(PlaidItem).where(PlaidItem.user_id == user_id))) is None


async def test_webhook_events_are_deduplicated_in_postgres(session: AsyncSession) -> None:
    store = SqlAlchemyPlaidStore(session)
    payload_hash = hashlib.sha256(f"body-{uuid.uuid4()}".encode()).hexdigest()
    release_hash = hashlib.sha256(f"release-{uuid.uuid4()}".encode()).hexdigest()

    try:
        event_id = await store.claim_webhook(
            payload_sha256=payload_hash,
            plaid_item_id="item-sandbox-123",
            webhook_type="ITEM",
            webhook_code="ERROR",
        )
        assert event_id is not None
        duplicate_id = await store.claim_webhook(
            payload_sha256=payload_hash,
            plaid_item_id="item-sandbox-123",
            webhook_type="ITEM",
            webhook_code="ERROR",
        )
        assert duplicate_id is None

        row = await session.scalar(
            select(WebhookEvent).where(WebhookEvent.payload_sha256 == payload_hash)
        )
        assert row is not None
        assert row.status == "failed"
        assert row.processed_at is None

        await store.finalize_webhook(event_id, "processed")
        await session.refresh(row)
        assert row.status == "processed"
        assert row.processed_at is not None
        with pytest.raises(ValueError):
            await store.finalize_webhook(event_id, "invalid-status")

        release_id = await store.claim_webhook(
            payload_sha256=release_hash,
            plaid_item_id="item-sandbox-123",
            webhook_type="ITEM",
            webhook_code="ERROR",
        )
        assert release_id is not None
        await store.release_webhook(release_id)
        released_row = await session.scalar(
            select(WebhookEvent).where(WebhookEvent.payload_sha256 == release_hash)
        )
        assert released_row is None
        reclaimed_id = await store.claim_webhook(
            payload_sha256=release_hash,
            plaid_item_id="item-sandbox-123",
            webhook_type="ITEM",
            webhook_code="ERROR",
        )
        assert reclaimed_id is not None
    finally:
        await _cleanup(
            session,
            auth0_subs=[],
            webhook_hashes=[payload_hash, release_hash],
        )

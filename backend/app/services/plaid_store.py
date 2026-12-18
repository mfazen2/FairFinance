"""Persistence boundary for Plaid connections and webhook events.

Every user-facing query filters by ``user_id``. Records carry only encrypted
token material; plaintext access tokens never reach this layer.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import EncryptedToken
from app.models.plaid_item import PlaidItem, PlaidItemStatus
from app.models.webhook_event import WEBHOOK_EVENT_STATUSES, WebhookEvent


class PlaidItemAlreadyExistsError(Exception):
    """Raised when the Plaid item is already linked locally."""


@dataclass(frozen=True)
class NewPlaidItem:
    user_id: uuid.UUID
    plaid_item_id: str = field(repr=False)
    institution_id: str
    token: EncryptedToken = field(repr=False)


@dataclass(frozen=True)
class PlaidItemRecord:
    id: uuid.UUID
    user_id: uuid.UUID
    plaid_item_id: str = field(repr=False)
    institution_id: str
    token: EncryptedToken = field(repr=False)
    status: PlaidItemStatus
    last_synced_at: datetime | None
    created_at: datetime


class PlaidItemStore(Protocol):
    async def create(self, item: NewPlaidItem) -> PlaidItemRecord: ...

    async def list_for_user(self, user_id: uuid.UUID) -> list[PlaidItemRecord]: ...

    async def get_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> PlaidItemRecord | None: ...

    async def delete_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> bool: ...

    async def update_status_by_plaid_item_id(
        self, plaid_item_id: str, status: PlaidItemStatus
    ) -> bool: ...

    async def mark_synced(
        self,
        item_ids: Sequence[uuid.UUID],
        *,
        user_id: uuid.UUID,
        synced_at: datetime,
    ) -> None: ...

    async def get_user_id_by_plaid_item_id(self, plaid_item_id: str) -> uuid.UUID | None: ...


class WebhookEventStore(Protocol):
    async def claim_webhook(
        self,
        *,
        payload_sha256: str,
        plaid_item_id: str | None,
        webhook_type: str,
        webhook_code: str,
    ) -> uuid.UUID | None: ...

    async def finalize_webhook(self, event_id: uuid.UUID, status: str) -> None: ...

    async def release_webhook(self, event_id: uuid.UUID) -> None: ...


class PlaidStore(PlaidItemStore, WebhookEventStore, Protocol):
    """Combined connection/webhook store used by the Plaid services."""


def _to_record(row: PlaidItem) -> PlaidItemRecord:
    return PlaidItemRecord(
        id=row.id,
        user_id=row.user_id,
        plaid_item_id=row.plaid_item_id,
        institution_id=row.institution_id,
        token=EncryptedToken(
            ciphertext=row.access_token_ct,
            nonce=row.access_token_nonce,
            key_version=row.token_key_version,
        ),
        status=PlaidItemStatus(row.status),
        last_synced_at=row.last_synced_at,
        created_at=row.created_at,
    )


class SqlAlchemyPlaidStore:
    """Postgres implementation scoped to a request session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, item: NewPlaidItem) -> PlaidItemRecord:
        row = PlaidItem(
            user_id=item.user_id,
            plaid_item_id=item.plaid_item_id,
            institution_id=item.institution_id,
            access_token_ct=item.token.ciphertext,
            access_token_nonce=item.token.nonce,
            token_key_version=item.token.key_version,
            status=PlaidItemStatus.active,
        )
        try:
            self._session.add(row)
            await self._session.flush()
            await self._session.refresh(row)
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise PlaidItemAlreadyExistsError from None
        return _to_record(row)

    async def list_for_user(self, user_id: uuid.UUID) -> list[PlaidItemRecord]:
        result = await self._session.scalars(
            select(PlaidItem)
            .where(PlaidItem.user_id == user_id)
            .order_by(PlaidItem.created_at, PlaidItem.id)
        )
        return [_to_record(row) for row in result.all()]

    async def get_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> PlaidItemRecord | None:
        row = await self._session.scalar(
            select(PlaidItem).where(
                PlaidItem.id == item_id,
                PlaidItem.user_id == user_id,
            )
        )
        return _to_record(row) if row is not None else None

    async def delete_owned(self, item_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        deleted_id = await self._session.scalar(
            delete(PlaidItem)
            .where(
                PlaidItem.id == item_id,
                PlaidItem.user_id == user_id,
            )
            .returning(PlaidItem.id)
        )
        await self._session.commit()
        return deleted_id is not None

    async def update_status_by_plaid_item_id(
        self, plaid_item_id: str, status: PlaidItemStatus
    ) -> bool:
        statement = (
            update(PlaidItem)
            .where(PlaidItem.plaid_item_id == plaid_item_id)
            .values(status=status, updated_at=func.now())
            .returning(PlaidItem.id)
        )
        updated_id = (await self._session.execute(statement)).scalar_one_or_none()
        await self._session.commit()
        return updated_id is not None

    async def mark_synced(
        self,
        item_ids: Sequence[uuid.UUID],
        *,
        user_id: uuid.UUID,
        synced_at: datetime,
    ) -> None:
        if not item_ids:
            return
        await self._session.execute(
            update(PlaidItem)
            .where(
                PlaidItem.user_id == user_id,
                PlaidItem.id.in_(item_ids),
            )
            .values(last_synced_at=synced_at, updated_at=func.now())
        )
        await self._session.commit()

    async def get_user_id_by_plaid_item_id(self, plaid_item_id: str) -> uuid.UUID | None:
        user_id = await self._session.scalar(
            select(PlaidItem.user_id).where(PlaidItem.plaid_item_id == plaid_item_id)
        )
        return user_id

    async def claim_webhook(
        self,
        *,
        payload_sha256: str,
        plaid_item_id: str | None,
        webhook_type: str,
        webhook_code: str,
    ) -> uuid.UUID | None:
        statement = (
            insert(WebhookEvent)
            .values(
                payload_sha256=payload_sha256,
                plaid_item_id=plaid_item_id,
                webhook_type=webhook_type,
                webhook_code=webhook_code,
                status="failed",
            )
            .on_conflict_do_nothing(index_elements=[WebhookEvent.payload_sha256])
            .returning(WebhookEvent.id)
        )
        event_id = (await self._session.execute(statement)).scalar_one_or_none()
        await self._session.commit()
        return event_id

    async def finalize_webhook(self, event_id: uuid.UUID, status: str) -> None:
        if status not in WEBHOOK_EVENT_STATUSES:
            raise ValueError("Invalid webhook event status")
        await self._session.execute(
            update(WebhookEvent)
            .where(WebhookEvent.id == event_id)
            .values(status=status, processed_at=func.now())
        )
        await self._session.commit()

    async def release_webhook(self, event_id: uuid.UUID) -> None:
        await self._session.execute(delete(WebhookEvent).where(WebhookEvent.id == event_id))
        await self._session.commit()

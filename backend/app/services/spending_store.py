"""Persistence boundary for category-level monthly spending snapshots.

Every query filters by ``user_id``. Only internal category keys, monthly
periods, and aggregated USD totals reach this layer.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.spending_snapshot import SpendingSnapshot


@dataclass(frozen=True)
class NewSpendingSnapshotRow:
    period_start: date
    period_end: date
    category_key: str
    total_amount: Decimal
    currency: str = "USD"


@dataclass(frozen=True)
class SpendingSnapshotRecord:
    id: uuid.UUID
    user_id: uuid.UUID
    period_start: date
    period_end: date
    category_key: str
    total_amount: Decimal
    currency: str
    computed_at: datetime


class SpendingStore(Protocol):
    async def replace_window(
        self,
        *,
        user_id: uuid.UUID,
        from_period_start: date,
        rows: Sequence[NewSpendingSnapshotRow],
        computed_at: datetime,
    ) -> None: ...

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        start_period: date,
        end_period: date,
    ) -> list[SpendingSnapshotRecord]: ...

    async def delete_for_user(self, user_id: uuid.UUID) -> int: ...


def _to_record(row: SpendingSnapshot) -> SpendingSnapshotRecord:
    return SpendingSnapshotRecord(
        id=row.id,
        user_id=row.user_id,
        period_start=row.period_start,
        period_end=row.period_end,
        category_key=row.category_key,
        total_amount=row.total_amount,
        currency=row.currency,
        computed_at=row.computed_at,
    )


class SqlAlchemySpendingStore:
    """Postgres implementation scoped to a request session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_window(
        self,
        *,
        user_id: uuid.UUID,
        from_period_start: date,
        rows: Sequence[NewSpendingSnapshotRow],
        computed_at: datetime,
    ) -> None:
        try:
            await self._session.execute(
                delete(SpendingSnapshot).where(
                    SpendingSnapshot.user_id == user_id,
                    SpendingSnapshot.period_start >= from_period_start,
                )
            )
            for row in rows:
                self._session.add(
                    SpendingSnapshot(
                        user_id=user_id,
                        period_start=row.period_start,
                        period_end=row.period_end,
                        category_key=row.category_key,
                        total_amount=row.total_amount,
                        currency=row.currency,
                        computed_at=computed_at,
                    )
                )
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        start_period: date,
        end_period: date,
    ) -> list[SpendingSnapshotRecord]:
        result = await self._session.scalars(
            select(SpendingSnapshot)
            .where(
                SpendingSnapshot.user_id == user_id,
                SpendingSnapshot.period_start >= start_period,
                SpendingSnapshot.period_start <= end_period,
            )
            .order_by(SpendingSnapshot.period_start, SpendingSnapshot.category_key)
        )
        return [_to_record(row) for row in result.all()]

    async def delete_for_user(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(SpendingSnapshot)
            .where(SpendingSnapshot.user_id == user_id)
            .returning(SpendingSnapshot.id)
        )
        deleted = len(result.scalars().all())
        await self._session.commit()
        return deleted

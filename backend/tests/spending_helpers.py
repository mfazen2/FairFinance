"""Test doubles for spending Phase 3 tests."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

from app.services.plaid_sdk import SpendTxn
from app.services.spending_store import (
    NewSpendingSnapshotRow,
    SpendingSnapshotRecord,
)

FIXED_NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


class InMemorySpendingStore:
    def __init__(self) -> None:
        self.rows: list[SpendingSnapshotRecord] = []
        self.replace_calls = 0

    async def replace_window(
        self,
        *,
        user_id: uuid.UUID,
        from_period_start: date,
        rows: Sequence[NewSpendingSnapshotRow],
        computed_at: datetime,
    ) -> None:
        self.replace_calls += 1
        self.rows = [
            row
            for row in self.rows
            if not (row.user_id == user_id and row.period_start >= from_period_start)
        ]
        for row in rows:
            self.rows.append(
                SpendingSnapshotRecord(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    period_start=row.period_start,
                    period_end=row.period_end,
                    category_key=row.category_key,
                    total_amount=row.total_amount,
                    currency=row.currency,
                    computed_at=computed_at,
                )
            )

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        start_period: date,
        end_period: date,
    ) -> list[SpendingSnapshotRecord]:
        return sorted(
            (
                row
                for row in self.rows
                if row.user_id == user_id and start_period <= row.period_start <= end_period
            ),
            key=lambda row: (row.period_start, row.category_key),
        )

    async def delete_for_user(self, user_id: uuid.UUID) -> int:
        before = len(self.rows)
        self.rows = [row for row in self.rows if row.user_id != user_id]
        return before - len(self.rows)


def make_txn(
    transaction_id: str,
    *,
    amount: str | Decimal = "10.00",
    tx_date: date | None = None,
    pfc_primary: str | None = "FOOD_AND_DRINK",
    pfc_detailed: str | None = "FOOD_AND_DRINK_RESTAURANT",
    confidence: str | None = "HIGH",
    currency: str | None = "USD",
    pending: bool = False,
    legacy_category: str | None = None,
) -> SpendTxn:
    return SpendTxn(
        id=transaction_id,
        date=tx_date or date(2026, 12, 10),
        amount=Decimal(str(amount)),
        pfc_primary=pfc_primary,
        pfc_detailed=pfc_detailed,
        confidence=confidence,
        currency=currency,
        pending=pending,
        legacy_category=legacy_category,
    )


def make_snapshot_row(
    period_start: date,
    category_key: str,
    total_amount: str,
    *,
    computed_at: datetime | None = None,
) -> SpendingSnapshotRecord:
    from calendar import monthrange

    last_day = monthrange(period_start.year, period_start.month)[1]
    return SpendingSnapshotRecord(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        period_start=period_start,
        period_end=date(period_start.year, period_start.month, last_day),
        category_key=category_key,
        total_amount=Decimal(total_amount),
        currency="USD",
        computed_at=computed_at or datetime(2026, 12, 1, tzinfo=UTC),
    )

"""In-memory caches and throttles for spending aggregates.

Summary responses are cached for up to 6 hours; recurring responses (which may
contain owner-only merchant names) are cached in memory for at most 5 minutes
and are never persisted. Webhooks invalidate the relevant entries.
"""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.schemas.spending import RecurringResponse, SpendingSummaryResponse


@dataclass
class _SummaryEntry:
    response: SpendingSummaryResponse
    expires_at: float


@dataclass
class _RecurringEntry:
    response: RecurringResponse
    expires_at: float


class SpendingCache:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._summary: dict[tuple[UUID, int], _SummaryEntry] = {}
        self._recurring: dict[UUID, _RecurringEntry] = {}
        self._dirty_summary: set[UUID] = set()
        self._refresh_attempts: dict[UUID, deque[float]] = {}
        self._last_plaid_refresh: dict[UUID, float] = {}

    def clear(self) -> None:
        self._summary.clear()
        self._recurring.clear()
        self._dirty_summary.clear()
        self._refresh_attempts.clear()
        self._last_plaid_refresh.clear()

    # Summary cache ---------------------------------------------------------
    def get_summary(self, user_id: UUID, months: int) -> SpendingSummaryResponse | None:
        entry = self._summary.get((user_id, months))
        if entry is None:
            return None
        if entry.expires_at <= self.clock():
            self._summary.pop((user_id, months), None)
            return None
        return entry.response.model_copy(deep=True)

    def set_summary(
        self,
        user_id: UUID,
        months: int,
        response: SpendingSummaryResponse,
        *,
        ttl_seconds: float,
    ) -> None:
        self._prune_summary()
        self._summary[(user_id, months)] = _SummaryEntry(
            response=response.model_copy(deep=True),
            expires_at=self.clock() + ttl_seconds,
        )

    def invalidate_summary(self, user_id: UUID) -> None:
        for key in [key for key in self._summary if key[0] == user_id]:
            self._summary.pop(key, None)
        self._dirty_summary.add(user_id)

    def is_summary_dirty(self, user_id: UUID) -> bool:
        return user_id in self._dirty_summary

    def mark_summary_dirty(self, user_id: UUID) -> None:
        self._dirty_summary.add(user_id)

    def clear_summary_dirty(self, user_id: UUID) -> None:
        self._dirty_summary.discard(user_id)

    def _prune_summary(self) -> None:
        now = self.clock()
        for key in [key for key, entry in self._summary.items() if entry.expires_at <= now]:
            self._summary.pop(key, None)

    # Recurring cache -------------------------------------------------------
    def get_recurring(self, user_id: UUID) -> RecurringResponse | None:
        entry = self._recurring.get(user_id)
        if entry is None:
            return None
        if entry.expires_at <= self.clock():
            self._recurring.pop(user_id, None)
            return None
        return entry.response.model_copy(deep=True)

    def set_recurring(
        self,
        user_id: UUID,
        response: RecurringResponse,
        *,
        ttl_seconds: float,
    ) -> None:
        self._recurring[user_id] = _RecurringEntry(
            response=response.model_copy(deep=True),
            expires_at=self.clock() + ttl_seconds,
        )

    def invalidate_recurring(self, user_id: UUID) -> None:
        self._recurring.pop(user_id, None)

    def invalidate_user(self, user_id: UUID) -> None:
        self.invalidate_summary(user_id)
        self.invalidate_recurring(user_id)

    # Refresh throttles -----------------------------------------------------
    def check_refresh_rate_limit(
        self,
        user_id: UUID,
        *,
        limit: int,
        window_seconds: float,
    ) -> float | None:
        """Record a refresh attempt or return seconds until the next allowed try."""

        now = self.clock()
        attempts = self._refresh_attempts.setdefault(user_id, deque())
        while attempts and now - attempts[0] >= window_seconds:
            attempts.popleft()
        if len(attempts) >= limit:
            retry_after = attempts[0] + window_seconds - now
            return max(retry_after, 0.0)
        attempts.append(now)
        return None

    def allow_plaid_refresh(self, item_id: UUID, *, min_interval_seconds: float) -> bool:
        now = self.clock()
        last = self._last_plaid_refresh.get(item_id)
        if last is not None and now - last < min_interval_seconds:
            return False
        self._last_plaid_refresh[item_id] = now
        return True

    def forget_item(self, item_id: UUID) -> None:
        self._last_plaid_refresh.pop(item_id, None)

    def snapshot_state(self) -> dict[str, Any]:
        """Test/debug helper exposing only counts, never cached payloads."""

        return {
            "summary_entries": len(self._summary),
            "recurring_entries": len(self._recurring),
            "dirty_users": len(self._dirty_summary),
        }

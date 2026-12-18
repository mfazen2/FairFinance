"""In-memory per-user sliding-window rate limiting.

Acceptable for the single-instance MVP; move to Redis before horizontal
scaling. Only request timestamps are kept in memory, never request payloads.
"""

import math
import time
from collections import deque
from collections.abc import Callable
from uuid import UUID

from app.core.errors import AppError


class SlidingWindowRateLimiter:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._attempts: dict[tuple[str, UUID], deque[float]] = {}

    def check(
        self,
        user_id: UUID,
        *,
        bucket: str,
        limit: int,
        window_seconds: float,
    ) -> float | None:
        """Record an attempt or return seconds until the next allowed try."""

        now = self._clock()
        key = (bucket, user_id)
        attempts = self._attempts.setdefault(key, deque())
        while attempts and now - attempts[0] >= window_seconds:
            attempts.popleft()
        if len(attempts) >= limit:
            return max(attempts[0] + window_seconds - now, 0.0)
        attempts.append(now)
        return None

    def clear(self) -> None:
        self._attempts.clear()


def rate_limit_error(retry_after_seconds: float, message: str) -> AppError:
    retry_after = max(1, math.ceil(retry_after_seconds))
    return AppError(
        429,
        "rate_limited",
        message,
        headers={"Retry-After": str(retry_after)},
    )

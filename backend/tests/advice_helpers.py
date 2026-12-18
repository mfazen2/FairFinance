"""Test doubles for Phase 4 advice tests."""

import uuid
from collections import deque
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.models.advice_feedback import AdviceFeedbackAction
from app.models.advice_run import AdviceRunStatus
from app.services.advice_store import (
    AdviceFeedbackRecord,
    AdviceRunRecord,
    NewAdviceFeedback,
    NewAdviceRun,
    UserSettingsRecord,
)
from app.services.llm import LLMError
from app.services.spending_store import SpendingSnapshotRecord


class InMemoryAdviceStore:
    def __init__(self) -> None:
        self.settings: dict[uuid.UUID, UserSettingsRecord] = {}
        self.runs: list[AdviceRunRecord] = []
        self.feedback: list[AdviceFeedbackRecord] = []

    async def get_settings(self, user_id: uuid.UUID) -> UserSettingsRecord | None:
        return self.settings.get(user_id)

    async def set_advice_enabled(
        self, user_id: uuid.UUID, *, advice_enabled: bool
    ) -> UserSettingsRecord:
        record = UserSettingsRecord(
            user_id=user_id,
            advice_enabled=advice_enabled,
            updated_at=datetime.now(UTC),
        )
        self.settings[user_id] = record
        return record

    async def create_run(self, run: NewAdviceRun) -> AdviceRunRecord:
        record = AdviceRunRecord(
            id=uuid.uuid4(),
            user_id=run.user_id,
            period_start=run.period_start,
            period_end=run.period_end,
            status=run.status,
            input_hash=run.input_hash,
            output_json=dict(run.output_json),
            model=run.model,
            created_at=run.created_at,
            expires_at=run.expires_at,
        )
        self.runs.append(record)
        return record

    async def get_run_owned(self, run_id: uuid.UUID, user_id: uuid.UUID) -> AdviceRunRecord | None:
        for record in self.runs:
            if record.id == run_id and record.user_id == user_id:
                return record
        return None

    async def find_cached_run(
        self,
        *,
        user_id: uuid.UUID,
        period_start: date,
        period_end: date,
        input_hash: str,
        now: datetime,
    ) -> AdviceRunRecord | None:
        matches = [
            record
            for record in self.runs
            if record.user_id == user_id
            and record.period_start == period_start
            and record.period_end == period_end
            and record.input_hash == input_hash
            and record.status in (AdviceRunStatus.completed, AdviceRunStatus.fallback)
            and record.expires_at > now
        ]
        if not matches:
            return None
        return max(matches, key=lambda record: (record.created_at, str(record.id)))

    async def find_latest_run(self, user_id: uuid.UUID, *, now: datetime) -> AdviceRunRecord | None:
        matches = [
            record
            for record in self.runs
            if record.user_id == user_id
            and record.status in (AdviceRunStatus.completed, AdviceRunStatus.fallback)
            and record.expires_at > now
        ]
        if not matches:
            return None
        return max(matches, key=lambda record: (record.created_at, str(record.id)))

    async def find_stale_run(
        self,
        user_id: uuid.UUID,
        *,
        created_after: datetime,
        before: datetime,
    ) -> AdviceRunRecord | None:
        matches = [
            record
            for record in self.runs
            if record.user_id == user_id
            and record.status == AdviceRunStatus.completed
            and created_after <= record.created_at <= before
        ]
        if not matches:
            return None
        return max(matches, key=lambda record: (record.created_at, str(record.id)))

    async def create_feedback(self, feedback: NewAdviceFeedback) -> AdviceFeedbackRecord:
        record = AdviceFeedbackRecord(
            id=uuid.uuid4(),
            user_id=feedback.user_id,
            advice_run_id=feedback.advice_run_id,
            suggestion_id=feedback.suggestion_id,
            category_key=feedback.category_key,
            action=feedback.action,
            created_at=feedback.created_at,
        )
        self.feedback.append(record)
        return record

    async def recent_feedback_categories(
        self,
        user_id: uuid.UUID,
        *,
        action: AdviceFeedbackAction,
        since: datetime,
    ) -> set[str]:
        return {
            record.category_key
            for record in self.feedback
            if record.user_id == user_id and record.action == action and record.created_at >= since
        }

    async def delete_runs_for_user(self, user_id: uuid.UUID) -> int:
        before = len(self.runs)
        self.runs = [run for run in self.runs if run.user_id != user_id]
        self.feedback = [item for item in self.feedback if item.user_id != user_id]
        return before - len(self.runs)


class FakeAdviceModel:
    model_name = "fake-advice-model"

    def __init__(self, responses: list[str | Exception] | None = None) -> None:
        self.responses: deque[str | Exception] = deque(responses or [])
        self.calls: list[tuple[str, str]] = []

    def queue(self, *responses: str | Exception) -> None:
        self.responses.extend(responses)

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self.responses:
            raise LLMError("fake model has no queued response")
        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response


class FakeRecurringSpendingService:
    def __init__(self, buckets: list[Any] | None = None) -> None:
        self.buckets = buckets or []
        self.calls = 0

    async def get_recurring(self, user: Any) -> Any:
        from app.schemas.spending import RecurringResponse

        self.calls += 1
        return RecurringResponse(services=[], buckets=self.buckets, note="test")


def make_snapshot(
    user_id: uuid.UUID,
    period_start: date,
    category_key: str,
    total: str | Decimal,
    *,
    computed_at: datetime | None = None,
) -> SpendingSnapshotRecord:
    import calendar

    last_day = calendar.monthrange(period_start.year, period_start.month)[1]
    return SpendingSnapshotRecord(
        id=uuid.uuid4(),
        user_id=user_id,
        period_start=period_start,
        period_end=date(period_start.year, period_start.month, last_day),
        category_key=category_key,
        total_amount=Decimal(str(total)),
        currency="USD",
        computed_at=computed_at or datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
    )


def valid_draft_json(**overrides: Any) -> str:
    import json

    payload: dict[str, Any] = {
        "encouragement": (
            "You're covering the essentials, and that's what matters most. "
            "If you'd like, one small swap could free up a little room."
        ),
        "suggestions": [
            {
                "category_key": "dining",
                "title": "Try one takeout swap",
                "message": (
                    "If you'd like a little more breathing room, swapping one takeout "
                    "meal for something simple at home could free up roughly $20–$40 a month."
                ),
                "first_step": "Pick one meal this week that's easy to make at home.",
                "estimated_monthly_savings_low": 20,
                "estimated_monthly_savings_high": 40,
                "effort": "low",
            }
        ],
    }
    payload.update(overrides)
    return json.dumps(payload)


def seed_advice_fixtures(
    spending_store: Any,
    user_id: uuid.UUID,
    *,
    today: date = date(2026, 12, 17),
) -> None:
    """Seed three full months of dining ($100/mo) plus a current-month amount."""

    months = [date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)]
    for month_start in months:
        spending_store.rows.append(make_snapshot(user_id, month_start, "dining", "100.00"))
    spending_store.rows.append(make_snapshot(user_id, date(2026, 12, 1), "dining", "35.00"))
    # Protected categories must never reach the AI payload.
    spending_store.rows.append(make_snapshot(user_id, date(2026, 11, 1), "rent", "1800.00"))
    spending_store.rows.append(make_snapshot(user_id, date(2026, 11, 1), "groceries", "400.00"))


def old_timestamp(hours: int = 1) -> datetime:
    return datetime(2026, 12, 17, 12, 0, tzinfo=UTC) - timedelta(hours=hours)

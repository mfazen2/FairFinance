"""Persistence boundary for advice runs, feedback, and the advice pause switch.

Every query filters by ``user_id``. Only validated advice output, the canonical
payload hash, structured feedback, and timestamps are stored.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.advice_feedback import AdviceFeedback, AdviceFeedbackAction
from app.models.advice_run import AdviceRun, AdviceRunStatus
from app.models.user_settings import UserSettings


@dataclass(frozen=True)
class UserSettingsRecord:
    user_id: uuid.UUID
    advice_enabled: bool
    updated_at: datetime | None


@dataclass(frozen=True)
class NewAdviceRun:
    user_id: uuid.UUID
    period_start: date
    period_end: date
    status: AdviceRunStatus
    input_hash: str
    output_json: dict[str, Any]
    model: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class AdviceRunRecord:
    id: uuid.UUID
    user_id: uuid.UUID
    period_start: date
    period_end: date
    status: AdviceRunStatus
    input_hash: str
    output_json: dict[str, Any]
    model: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class NewAdviceFeedback:
    user_id: uuid.UUID
    advice_run_id: uuid.UUID
    suggestion_id: str
    category_key: str
    action: AdviceFeedbackAction
    created_at: datetime


@dataclass(frozen=True)
class AdviceFeedbackRecord:
    id: uuid.UUID
    user_id: uuid.UUID
    advice_run_id: uuid.UUID
    suggestion_id: str
    category_key: str
    action: AdviceFeedbackAction
    created_at: datetime


class AdviceStore(Protocol):
    async def get_settings(self, user_id: uuid.UUID) -> UserSettingsRecord | None: ...

    async def set_advice_enabled(
        self, user_id: uuid.UUID, *, advice_enabled: bool
    ) -> UserSettingsRecord: ...

    async def create_run(self, run: NewAdviceRun) -> AdviceRunRecord: ...

    async def get_run_owned(
        self, run_id: uuid.UUID, user_id: uuid.UUID
    ) -> AdviceRunRecord | None: ...

    async def find_cached_run(
        self,
        *,
        user_id: uuid.UUID,
        period_start: date,
        period_end: date,
        input_hash: str,
        now: datetime,
    ) -> AdviceRunRecord | None: ...

    async def find_latest_run(
        self, user_id: uuid.UUID, *, now: datetime
    ) -> AdviceRunRecord | None: ...

    async def find_stale_run(
        self,
        user_id: uuid.UUID,
        *,
        created_after: datetime,
        before: datetime,
    ) -> AdviceRunRecord | None: ...

    async def create_feedback(self, feedback: NewAdviceFeedback) -> AdviceFeedbackRecord: ...

    async def recent_feedback_categories(
        self,
        user_id: uuid.UUID,
        *,
        action: AdviceFeedbackAction,
        since: datetime,
    ) -> set[str]: ...

    async def delete_runs_for_user(self, user_id: uuid.UUID) -> int: ...


def _to_settings(row: UserSettings) -> UserSettingsRecord:
    return UserSettingsRecord(
        user_id=row.user_id,
        advice_enabled=row.advice_enabled,
        updated_at=row.updated_at,
    )


def _to_run(row: AdviceRun) -> AdviceRunRecord:
    return AdviceRunRecord(
        id=row.id,
        user_id=row.user_id,
        period_start=row.period_start,
        period_end=row.period_end,
        status=AdviceRunStatus(row.status),
        input_hash=row.input_hash,
        output_json=dict(row.output_json),
        model=row.model,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


def _to_feedback(row: AdviceFeedback) -> AdviceFeedbackRecord:
    return AdviceFeedbackRecord(
        id=row.id,
        user_id=row.user_id,
        advice_run_id=row.advice_run_id,
        suggestion_id=row.suggestion_id,
        category_key=row.category_key,
        action=AdviceFeedbackAction(row.action),
        created_at=row.created_at,
    )


class SqlAlchemyAdviceStore:
    """Postgres implementation scoped to a request session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_settings(self, user_id: uuid.UUID) -> UserSettingsRecord | None:
        row = await self._session.scalar(
            select(UserSettings).where(UserSettings.user_id == user_id)
        )
        return _to_settings(row) if row is not None else None

    async def set_advice_enabled(
        self, user_id: uuid.UUID, *, advice_enabled: bool
    ) -> UserSettingsRecord:
        statement = (
            insert(UserSettings)
            .values(user_id=user_id, advice_enabled=advice_enabled)
            .on_conflict_do_update(
                index_elements=[UserSettings.user_id],
                set_={"advice_enabled": advice_enabled, "updated_at": func.now()},
            )
            .returning(UserSettings)
        )
        try:
            row = (await self._session.execute(statement)).scalar_one()
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return _to_settings(row)

    async def create_run(self, run: NewAdviceRun) -> AdviceRunRecord:
        row = AdviceRun(
            user_id=run.user_id,
            period_start=run.period_start,
            period_end=run.period_end,
            status=run.status,
            input_hash=run.input_hash,
            output_json=run.output_json,
            model=run.model,
            created_at=run.created_at,
            expires_at=run.expires_at,
        )
        try:
            self._session.add(row)
            await self._session.flush()
            await self._session.refresh(row)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return _to_run(row)

    async def get_run_owned(self, run_id: uuid.UUID, user_id: uuid.UUID) -> AdviceRunRecord | None:
        row = await self._session.scalar(
            select(AdviceRun).where(
                AdviceRun.id == run_id,
                AdviceRun.user_id == user_id,
            )
        )
        return _to_run(row) if row is not None else None

    async def find_cached_run(
        self,
        *,
        user_id: uuid.UUID,
        period_start: date,
        period_end: date,
        input_hash: str,
        now: datetime,
    ) -> AdviceRunRecord | None:
        row = await self._session.scalar(
            select(AdviceRun)
            .where(
                AdviceRun.user_id == user_id,
                AdviceRun.period_start == period_start,
                AdviceRun.period_end == period_end,
                AdviceRun.input_hash == input_hash,
                AdviceRun.status.in_((AdviceRunStatus.completed, AdviceRunStatus.fallback)),
                AdviceRun.expires_at > now,
            )
            .order_by(AdviceRun.created_at.desc(), AdviceRun.id.desc())
            .limit(1)
        )
        return _to_run(row) if row is not None else None

    async def find_latest_run(self, user_id: uuid.UUID, *, now: datetime) -> AdviceRunRecord | None:
        row = await self._session.scalar(
            select(AdviceRun)
            .where(
                AdviceRun.user_id == user_id,
                AdviceRun.status.in_((AdviceRunStatus.completed, AdviceRunStatus.fallback)),
                AdviceRun.expires_at > now,
            )
            .order_by(AdviceRun.created_at.desc(), AdviceRun.id.desc())
            .limit(1)
        )
        return _to_run(row) if row is not None else None

    async def find_stale_run(
        self,
        user_id: uuid.UUID,
        *,
        created_after: datetime,
        before: datetime,
    ) -> AdviceRunRecord | None:
        row = await self._session.scalar(
            select(AdviceRun)
            .where(
                AdviceRun.user_id == user_id,
                AdviceRun.status == AdviceRunStatus.completed,
                AdviceRun.created_at >= created_after,
                AdviceRun.created_at <= before,
            )
            .order_by(AdviceRun.created_at.desc(), AdviceRun.id.desc())
            .limit(1)
        )
        return _to_run(row) if row is not None else None

    async def create_feedback(self, feedback: NewAdviceFeedback) -> AdviceFeedbackRecord:
        row = AdviceFeedback(
            user_id=feedback.user_id,
            advice_run_id=feedback.advice_run_id,
            suggestion_id=feedback.suggestion_id,
            category_key=feedback.category_key,
            action=feedback.action,
            created_at=feedback.created_at,
        )
        try:
            self._session.add(row)
            await self._session.flush()
            await self._session.refresh(row)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise
        return _to_feedback(row)

    async def recent_feedback_categories(
        self,
        user_id: uuid.UUID,
        *,
        action: AdviceFeedbackAction,
        since: datetime,
    ) -> set[str]:
        result = await self._session.scalars(
            select(AdviceFeedback.category_key).where(
                AdviceFeedback.user_id == user_id,
                AdviceFeedback.action == action,
                AdviceFeedback.created_at >= since,
            )
        )
        return set(result.all())

    async def delete_runs_for_user(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(AdviceRun).where(AdviceRun.user_id == user_id).returning(AdviceRun.id)
        )
        deleted = len(result.scalars().all())
        await self._session.commit()
        return deleted

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta

import pytest
from app.db.session import async_session_factory, ping_database
from app.models.advice_feedback import AdviceFeedback, AdviceFeedbackAction
from app.models.advice_run import AdviceRun, AdviceRunStatus
from app.models.user import User
from app.models.user_settings import UserSettings
from app.services.advice_store import (
    NewAdviceFeedback,
    NewAdviceRun,
    SqlAlchemyAdviceStore,
)
from app.services.users import SqlAlchemyUserStore
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

USER_SETTINGS_COLUMNS = {"user_id", "advice_enabled", "updated_at"}
ADVICE_RUN_COLUMNS = {
    "id",
    "user_id",
    "period_start",
    "period_end",
    "status",
    "input_hash",
    "output_json",
    "model",
    "created_at",
    "expires_at",
}
ADVICE_FEEDBACK_COLUMNS = {
    "id",
    "user_id",
    "advice_run_id",
    "suggestion_id",
    "category_key",
    "action",
    "created_at",
}
FORBIDDEN_COLUMN_FRAGMENTS = (
    "email",
    "name",
    "merchant",
    "location",
    "account",
    "balance",
    "income",
    "payload",
    "prompt",
    "free_text",
    "message",
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    try:
        await ping_database()
    except Exception:
        pytest.skip("Postgres is not available")
    async with async_session_factory() as db_session:
        yield db_session


async def _make_user(session: AsyncSession) -> tuple[uuid.UUID, str]:
    auth0_sub = f"auth0|advice-test-{uuid.uuid4()}"
    user = await SqlAlchemyUserStore(session).get_or_create(auth0_sub)
    return user.id, auth0_sub


async def _cleanup(session: AsyncSession, auth0_subs: list[str]) -> None:
    await session.rollback()
    await session.execute(delete(User).where(User.auth0_sub.in_(auth0_subs)))
    await session.commit()


def _run(
    user_id: uuid.UUID,
    *,
    now: datetime,
    hash_char: str = "a",
    status: AdviceRunStatus = AdviceRunStatus.completed,
    expires_hours: int = 24,
    model: str = "test-model",
) -> NewAdviceRun:
    return NewAdviceRun(
        user_id=user_id,
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 30),
        status=status,
        input_hash=hash_char * 64,
        output_json={
            "encouragement": "You're covering the essentials.",
            "suggestions": [],
        },
        model=model,
        created_at=now,
        expires_at=now + timedelta(hours=expires_hours),
    )


def test_advice_tables_store_only_minimal_columns() -> None:
    assert set(UserSettings.__table__.columns.keys()) == USER_SETTINGS_COLUMNS
    assert set(AdviceRun.__table__.columns.keys()) == ADVICE_RUN_COLUMNS
    assert set(AdviceFeedback.__table__.columns.keys()) == ADVICE_FEEDBACK_COLUMNS
    for table in (UserSettings, AdviceRun, AdviceFeedback):
        columns = set(table.__table__.columns.keys())
        for fragment in FORBIDDEN_COLUMN_FRAGMENTS:
            assert all(fragment not in column for column in columns)
    assert "input_hash" in ADVICE_RUN_COLUMNS
    assert "payload_json" not in ADVICE_RUN_COLUMNS


async def test_settings_default_and_upsert_are_user_scoped(session: AsyncSession) -> None:
    user_id, sub = await _make_user(session)
    other_id, other_sub = await _make_user(session)
    store = SqlAlchemyAdviceStore(session)
    try:
        assert await store.get_settings(user_id) is None
        created = await store.set_advice_enabled(user_id, advice_enabled=False)
        assert created.user_id == user_id
        assert created.advice_enabled is False
        assert created.updated_at is not None

        updated = await store.set_advice_enabled(user_id, advice_enabled=True)
        assert updated.user_id == user_id
        assert updated.advice_enabled is True
        assert await store.get_settings(other_id) is None

        rows = (
            await session.scalars(select(UserSettings).where(UserSettings.user_id == user_id))
        ).all()
        assert len(rows) == 1
        assert rows[0].advice_enabled is True
    finally:
        await _cleanup(session, [sub, other_sub])


async def test_runs_cache_latest_stale_and_ownership(session: AsyncSession) -> None:
    user_id, sub = await _make_user(session)
    other_id, other_sub = await _make_user(session)
    store = SqlAlchemyAdviceStore(session)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    try:
        old = await store.create_run(
            _run(user_id, now=now - timedelta(days=3), hash_char="b", expires_hours=-1)
        )
        current = await store.create_run(_run(user_id, now=now, hash_char="a"))
        other = await store.create_run(_run(other_id, now=now, hash_char="a"))

        cached = await store.find_cached_run(
            user_id=user_id,
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 30),
            input_hash="a" * 64,
            now=now,
        )
        assert cached is not None
        assert cached.id == current.id
        assert cached.output_json == current.output_json
        assert cached.status == AdviceRunStatus.completed

        # Expired hash b is neither a cache hit nor the latest run.
        assert (
            await store.find_cached_run(
                user_id=user_id,
                period_start=date(2026, 9, 1),
                period_end=date(2026, 11, 30),
                input_hash="b" * 64,
                now=now,
            )
            is None
        )
        latest = await store.find_latest_run(user_id, now=now)
        assert latest is not None
        assert latest.id == current.id

        # Other users never see this user's runs.
        assert await store.get_run_owned(current.id, other_id) is None
        other_latest = await store.find_latest_run(other_id, now=now)
        assert other_latest is not None
        assert other_latest.id == other.id
        assert (
            await store.find_cached_run(
                user_id=other_id,
                period_start=date(2026, 9, 1),
                period_end=date(2026, 11, 30),
                input_hash="a" * 64,
                now=now,
            )
        ).id == other.id

        stale = await store.find_stale_run(
            user_id,
            created_after=now - timedelta(days=7),
            before=now,
        )
        assert stale is not None
        assert stale.id == current.id

        # An expired run is not returned as latest; only completed runs are stale.
        fallback = await store.create_run(
            _run(user_id, now=now, hash_char="c", status=AdviceRunStatus.fallback)
        )
        assert (
            await store.find_stale_run(
                user_id,
                created_after=now - timedelta(days=7),
                before=now,
            )
        ).id == current.id
        assert fallback.status == AdviceRunStatus.fallback
        assert old.id != current.id
    finally:
        await _cleanup(session, [sub, other_sub])


async def test_feedback_is_structured_and_cascades_with_run(session: AsyncSession) -> None:
    user_id, sub = await _make_user(session)
    store = SqlAlchemyAdviceStore(session)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    try:
        run = await store.create_run(_run(user_id, now=now))
        await store.create_feedback(
            NewAdviceFeedback(
                user_id=user_id,
                advice_run_id=run.id,
                suggestion_id="s1",
                category_key="dining",
                action=AdviceFeedbackAction.not_for_me,
                created_at=now,
            )
        )
        await store.create_feedback(
            NewAdviceFeedback(
                user_id=user_id,
                advice_run_id=run.id,
                suggestion_id="s2",
                category_key="coffee",
                action=AdviceFeedbackAction.helpful,
                created_at=now - timedelta(days=40),
            )
        )
        recent = await store.recent_feedback_categories(
            user_id,
            action=AdviceFeedbackAction.not_for_me,
            since=now - timedelta(days=30),
        )
        assert recent == {"dining"}

        # Deleting the run cascades to its feedback rows.
        await session.delete(await session.get(AdviceRun, run.id))
        await session.commit()
        remaining = await session.scalar(
            select(func.count())
            .select_from(AdviceFeedback)
            .where(AdviceFeedback.advice_run_id == run.id)
        )
        assert remaining == 0
    finally:
        await _cleanup(session, [sub])


async def test_deleting_user_cascades_advice_data(session: AsyncSession) -> None:
    user_id, sub = await _make_user(session)
    store = SqlAlchemyAdviceStore(session)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    try:
        await store.set_advice_enabled(user_id, advice_enabled=False)
        run = await store.create_run(_run(user_id, now=now))
        await store.create_feedback(
            NewAdviceFeedback(
                user_id=user_id,
                advice_run_id=run.id,
                suggestion_id="s1",
                category_key="dining",
                action=AdviceFeedbackAction.dismiss,
                created_at=now,
            )
        )
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()

        for model in (UserSettings, AdviceRun, AdviceFeedback):
            count = await session.scalar(
                select(func.count()).select_from(model).where(model.user_id == user_id)
            )
            assert count == 0
    finally:
        await _cleanup(session, [sub])

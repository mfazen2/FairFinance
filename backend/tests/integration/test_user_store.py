import asyncio
import uuid

import pytest
from app.db.session import async_session_factory, ping_database
from app.models.user import User
from app.services.users import SqlAlchemyUserStore
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
async def session() -> AsyncSession:
    try:
        await ping_database()
    except Exception:
        pytest.skip("Postgres is not available")

    async with async_session_factory() as db_session:
        yield db_session


async def _cleanup(session: AsyncSession, auth0_sub: str) -> None:
    await session.execute(delete(User).where(User.auth0_sub == auth0_sub))
    await session.commit()


async def test_get_or_create_is_idempotent(session: AsyncSession) -> None:
    auth0_sub = f"auth0|test-{uuid.uuid4()}"
    store = SqlAlchemyUserStore(session)

    try:
        first = await store.get_or_create(auth0_sub)
        second = await store.get_or_create(auth0_sub)

        assert first.id == second.id
        assert first.auth0_sub == auth0_sub
        assert first.created_at.tzinfo is not None
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.auth0_sub == auth0_sub)
        )
        assert count == 1
    finally:
        await _cleanup(session, auth0_sub)


async def test_concurrent_provisioning_creates_one_row() -> None:
    auth0_sub = f"auth0|test-{uuid.uuid4()}"

    try:
        async with (
            async_session_factory() as first_session,
            async_session_factory() as second_session,
        ):
            first_store = SqlAlchemyUserStore(first_session)
            second_store = SqlAlchemyUserStore(second_session)

            first, second = await asyncio.gather(
                first_store.get_or_create(auth0_sub),
                second_store.get_or_create(auth0_sub),
            )

        assert first.id == second.id

        async with async_session_factory() as check_session:
            count = await check_session.scalar(
                select(func.count()).select_from(User).where(User.auth0_sub == auth0_sub)
            )
            assert count == 1
    finally:
        async with async_session_factory() as cleanup_session:
            await _cleanup(cleanup_session, auth0_sub)


def test_user_table_stores_only_identity_and_timestamps() -> None:
    assert set(User.__table__.columns.keys()) == {
        "id",
        "auth0_sub",
        "created_at",
        "updated_at",
    }

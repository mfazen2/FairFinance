import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from app.db.session import async_session_factory, ping_database
from app.models.spending_snapshot import SpendingSnapshot
from app.models.user import User
from app.services.spending_store import (
    NewSpendingSnapshotRow,
    SqlAlchemySpendingStore,
)
from app.services.users import SqlAlchemyUserStore
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

SPENDING_SNAPSHOT_COLUMNS = {
    "id",
    "user_id",
    "period_start",
    "period_end",
    "category_key",
    "total_amount",
    "currency",
    "computed_at",
}


@pytest.fixture
async def session() -> AsyncSession:
    try:
        await ping_database()
    except Exception:
        pytest.skip("Postgres is not available")

    async with async_session_factory() as db_session:
        yield db_session


async def _make_user(session: AsyncSession) -> tuple[uuid.UUID, str]:
    auth0_sub = f"auth0|spending-test-{uuid.uuid4()}"
    user = await SqlAlchemyUserStore(session).get_or_create(auth0_sub)
    return user.id, auth0_sub


async def _cleanup(session: AsyncSession, auth0_subs: list[str]) -> None:
    await session.rollback()
    await session.execute(delete(User).where(User.auth0_sub.in_(auth0_subs)))
    await session.commit()


def _row(period_start: date, category_key: str, total: str) -> NewSpendingSnapshotRow:
    if period_start.month == 12:
        period_end = date(period_start.year, 12, 31)
    else:
        period_end = date(period_start.year, period_start.month + 1, 1) - timedelta(days=1)
    return NewSpendingSnapshotRow(
        period_start=period_start,
        period_end=period_end,
        category_key=category_key,
        total_amount=Decimal(total),
        currency="USD",
    )


def test_spending_snapshots_table_stores_only_aggregate_columns() -> None:
    assert set(SpendingSnapshot.__table__.columns.keys()) == SPENDING_SNAPSHOT_COLUMNS


async def test_replace_window_is_user_scoped_and_transactional(session: AsyncSession) -> None:
    user_id, auth0_sub = await _make_user(session)
    other_id, other_sub = await _make_user(session)
    store = SqlAlchemySpendingStore(session)
    computed_at = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

    try:
        await store.replace_window(
            user_id=user_id,
            from_period_start=date(2026, 9, 1),
            rows=[
                _row(date(2026, 9, 1), "dining", "10.00"),
                _row(date(2026, 9, 1), "rent", "1000.00"),
                _row(date(2026, 10, 1), "dining", "20.00"),
                _row(date(2026, 12, 1), "dining", "30.00"),
            ],
            computed_at=computed_at,
        )
        await store.replace_window(
            user_id=other_id,
            from_period_start=date(2026, 10, 1),
            rows=[_row(date(2026, 10, 1), "dining", "99.00")],
            computed_at=computed_at,
        )

        initial = await store.list_for_user(
            user_id,
            start_period=date(2026, 9, 1),
            end_period=date(2026, 12, 1),
        )
        assert [(row.period_start, row.category_key, row.total_amount) for row in initial] == [
            (date(2026, 9, 1), "dining", Decimal("10.00")),
            (date(2026, 9, 1), "rent", Decimal("1000.00")),
            (date(2026, 10, 1), "dining", Decimal("20.00")),
            (date(2026, 12, 1), "dining", Decimal("30.00")),
        ]
        assert all(row.user_id == user_id for row in initial)
        assert all(row.currency == "USD" for row in initial)
        assert all(row.computed_at.tzinfo is not None for row in initial)
        assert initial[0].period_end == date(2026, 9, 30)

        # Replacing from October must remove October-December rows for this user only.
        second_computed_at = computed_at + timedelta(hours=1)
        await store.replace_window(
            user_id=user_id,
            from_period_start=date(2026, 10, 1),
            rows=[
                _row(date(2026, 10, 1), "dining", "25.50"),
                _row(date(2026, 11, 1), "groceries", "50.00"),
            ],
            computed_at=second_computed_at,
        )

        replaced = await store.list_for_user(
            user_id,
            start_period=date(2026, 9, 1),
            end_period=date(2026, 12, 1),
        )
        assert [(row.period_start, row.category_key, row.total_amount) for row in replaced] == [
            (date(2026, 9, 1), "dining", Decimal("10.00")),
            (date(2026, 9, 1), "rent", Decimal("1000.00")),
            (date(2026, 10, 1), "dining", Decimal("25.50")),
            (date(2026, 11, 1), "groceries", Decimal("50.00")),
        ]
        assert replaced[2].computed_at == second_computed_at

        other_rows = await store.list_for_user(
            other_id,
            start_period=date(2026, 9, 1),
            end_period=date(2026, 12, 1),
        )
        assert [(row.period_start, row.category_key, row.total_amount) for row in other_rows] == [
            (date(2026, 10, 1), "dining", Decimal("99.00")),
        ]

        # Range filtering is inclusive on both ends.
        limited = await store.list_for_user(
            user_id,
            start_period=date(2026, 10, 1),
            end_period=date(2026, 10, 1),
        )
        assert [(row.category_key, row.total_amount) for row in limited] == [
            ("dining", Decimal("25.50"))
        ]

        async with async_session_factory() as check_session:
            raw_count = len(
                (
                    await check_session.scalars(
                        select(SpendingSnapshot).where(SpendingSnapshot.user_id == user_id)
                    )
                ).all()
            )
        assert raw_count == 4

        assert await store.delete_for_user(user_id) == 4
        assert await store.delete_for_user(user_id) == 0
        assert (
            await store.list_for_user(
                user_id,
                start_period=date(2026, 9, 1),
                end_period=date(2026, 12, 1),
            )
            == []
        )
        still_other = await store.list_for_user(
            other_id,
            start_period=date(2026, 9, 1),
            end_period=date(2026, 12, 1),
        )
        assert len(still_other) == 1
    finally:
        await _cleanup(session, [auth0_sub, other_sub])


async def test_deleting_user_cascades_spending_snapshots(session: AsyncSession) -> None:
    user_id, auth0_sub = await _make_user(session)
    store = SqlAlchemySpendingStore(session)
    await store.replace_window(
        user_id=user_id,
        from_period_start=date(2026, 12, 1),
        rows=[_row(date(2026, 12, 1), "dining", "10.00")],
        computed_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
    )

    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()

    assert (
        await session.scalar(select(SpendingSnapshot).where(SpendingSnapshot.user_id == user_id))
    ) is None


async def test_spending_snapshots_unique_per_user_period_category(session: AsyncSession) -> None:
    user_id, auth0_sub = await _make_user(session)
    store = SqlAlchemySpendingStore(session)

    try:
        await store.replace_window(
            user_id=user_id,
            from_period_start=date(2026, 12, 1),
            rows=[_row(date(2026, 12, 1), "dining", "10.00")],
            computed_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        )
        # Replacing the same window is idempotent at the row level.
        await store.replace_window(
            user_id=user_id,
            from_period_start=date(2026, 12, 1),
            rows=[_row(date(2026, 12, 1), "dining", "12.00")],
            computed_at=datetime(2026, 12, 17, 13, 0, tzinfo=UTC),
        )
        rows = await store.list_for_user(
            user_id,
            start_period=date(2026, 12, 1),
            end_period=date(2026, 12, 1),
        )
        assert len(rows) == 1
        assert rows[0].total_amount == Decimal("12.00")
    finally:
        await _cleanup(session, [auth0_sub])

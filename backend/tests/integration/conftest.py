"""Fixtures for database integration tests."""

from collections.abc import AsyncIterator

import pytest
from app.db.session import close_database


@pytest.fixture(autouse=True)
async def dispose_engine_between_tests() -> AsyncIterator[None]:
    """Avoid reusing asyncpg pooled connections across pytest event loops."""

    yield
    await close_database()

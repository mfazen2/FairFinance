import logging
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.url import normalize_database_url

logger = logging.getLogger(__name__)

settings = get_settings()
database_url = normalize_database_url(settings.database_url)


def _engine_options(url: URL) -> dict[str, Any]:
    options: dict[str, Any] = {"pool_pre_ping": True}
    # Neon's pooler (PgBouncer) does not support prepared statement caching.
    host = url.host or ""
    if "neon.tech" in host or "pooler" in host:
        options["connect_args"] = {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }
    return options


engine = create_async_engine(database_url, **_engine_options(database_url))
async_session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        yield session


async def ping_database() -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def database_health() -> bool:
    try:
        await ping_database()
    except Exception:
        # Do not log driver errors: connection strings can contain credentials.
        logger.warning("Database readiness check failed")
        return False
    return True


async def close_database() -> None:
    await engine.dispose()

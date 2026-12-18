from sqlalchemy.engine import URL, make_url


def normalize_database_url(raw: str) -> URL:
    """Return a SQLAlchemy URL that asyncpg understands.

    Neon and other providers often hand out `?sslmode=require`, while the
    SQLAlchemy asyncpg dialect forwards query parameters as `connect()`
    keyword arguments. asyncpg expects `ssl=require` instead.
    """

    url = make_url(raw)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")

    query = dict(url.query)
    if "sslmode" in query and "ssl" not in query:
        query["ssl"] = query.pop("sslmode")
    # asyncpg does not accept libpq's channel_binding parameter.
    query.pop("channel_binding", None)

    return url.set(query=query)

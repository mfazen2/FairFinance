from app.db.url import normalize_database_url


def test_sslmode_is_converted_to_asyncpg_ssl_parameter() -> None:
    url = normalize_database_url("postgresql+asyncpg://user:pass@host/db?sslmode=require")

    assert url.query["ssl"] == "require"
    assert "sslmode" not in url.query


def test_existing_ssl_parameter_is_preserved() -> None:
    url = normalize_database_url("postgresql+asyncpg://user:pass@host/db?ssl=require")

    assert url.query["ssl"] == "require"


def test_plain_postgresql_url_uses_asyncpg_driver() -> None:
    url = normalize_database_url("postgresql://user:pass@host/db")

    assert url.drivername == "postgresql+asyncpg"


def test_channel_binding_is_removed_for_asyncpg() -> None:
    url = normalize_database_url(
        "postgresql://user:pass@host/db?sslmode=require&channel_binding=require"
    )

    assert url.query == {"ssl": "require"}

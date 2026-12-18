from app.db.session import _engine_options
from app.db.url import normalize_database_url


def test_neon_pooler_disables_prepared_statement_caches() -> None:
    url = normalize_database_url(
        "postgresql+asyncpg://user:pass@ep-example-pooler.us-east-2.aws.neon.tech/db"
    )

    options = _engine_options(url)

    assert options["connect_args"] == {
        "statement_cache_size": 0,
        "prepared_statement_cache_size": 0,
    }


def test_direct_connection_keeps_default_statement_settings() -> None:
    url = normalize_database_url("postgresql+asyncpg://user:pass@db.example.com/db")

    options = _engine_options(url)

    assert "connect_args" not in options

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.crypto import decode_token_key

AppEnv = Literal["local", "test", "staging", "production"]


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Finance Dashboard API"
    app_version: str = "0.1.0"
    app_env: AppEnv = "local"
    debug: bool = False
    log_level: str = "INFO"
    frontend_origin: str = "http://localhost:5173"

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/finance"

    auth0_domain: str = ""
    auth0_audience: str = ""
    auth0_issuer: str = ""
    auth0_mgmt_client_id: str = ""
    auth0_mgmt_client_secret: SecretStr = SecretStr("")
    auth_test_mode: bool = False
    auth_test_secret: SecretStr = SecretStr("")
    auth_jwks_cache_ttl_seconds: int = 3600
    auth_jwks_min_refresh_seconds: int = 30
    auth_leeway_seconds: int = 30

    plaid_client_id: str = ""
    plaid_secret: SecretStr = SecretStr("")
    plaid_env: Literal["sandbox", "development", "production"] = "sandbox"
    plaid_client_name: str = "Finance Dashboard"
    plaid_webhook_url: str = ""
    plaid_redirect_uri: str = "http://localhost:5173/plaid-oauth"

    token_encryption_key: SecretStr = SecretStr("")
    token_encryption_previous_keys: dict[int, SecretStr] = Field(default_factory=dict)
    token_key_version: int = 1

    llm_provider: str = "openai"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    search_provider: str = "tavily"
    search_api_key: SecretStr = SecretStr("")

    llm_timeout_seconds: int = 20
    advice_cache_ttl_hours: int = 24
    advice_generations_per_day: int = 5
    advice_feedback_limit_per_hour: int = 60
    deal_cache_ttl_hours: int = 24
    snapshot_retention_days: int = 180
    advice_retention_days: int = 90
    spending_cache_ttl_seconds: int = 6 * 60 * 60
    recurring_cache_ttl_seconds: int = 5 * 60
    spending_refresh_limit_per_hour: int = 10
    plaid_link_token_limit_per_hour: int = 10
    plaid_exchange_limit_per_hour: int = 10
    plaid_refresh_min_interval_seconds: int = 60 * 60
    rate_limit_enabled: bool = True
    sentry_dsn: str = ""

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origin.split(",") if origin.strip()]

    @property
    def is_local_or_test(self) -> bool:
        return self.app_env in {"local", "test"}

    @property
    def auth0_jwks_url(self) -> str:
        return f"https://{self.auth0_domain}/.well-known/jwks.json"

    @property
    def auth0_is_configured(self) -> bool:
        return bool(self.auth0_domain and self.auth0_audience and self.auth0_issuer)

    @property
    def plaid_is_configured(self) -> bool:
        return bool(self.plaid_client_id and self.plaid_secret.get_secret_value())

    @field_validator("token_encryption_key")
    @classmethod
    def validate_token_encryption_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if raw:
            decode_token_key(raw)
            return SecretStr(raw)
        return SecretStr("")

    @field_validator("token_encryption_previous_keys")
    @classmethod
    def validate_previous_token_encryption_keys(
        cls, value: dict[int, SecretStr]
    ) -> dict[int, SecretStr]:
        validated: dict[int, SecretStr] = {}
        for version, secret in value.items():
            if version < 1:
                raise ValueError("Previous token key versions must be positive integers")
            raw = secret.get_secret_value().strip()
            if raw:
                decode_token_key(raw)
                validated[version] = SecretStr(raw)
        return validated

    @field_validator("token_key_version")
    @classmethod
    def validate_token_key_version(cls, value: int) -> int:
        if value < 1:
            raise ValueError("TOKEN_KEY_VERSION must be a positive integer")
        return value

    @model_validator(mode="after")
    def validate_environment(self) -> "Settings":
        domain = self.auth0_domain.strip().lower()
        if domain.startswith("https://"):
            domain = domain.removeprefix("https://")
        elif domain.startswith("http://"):
            domain = domain.removeprefix("http://")
        domain = domain.rstrip("/")
        if "/" in domain or "?" in domain or "#" in domain:
            raise ValueError("AUTH0_DOMAIN must be a hostname, not a URL with a path")
        self.auth0_domain = domain

        issuer = self.auth0_issuer.strip()
        if issuer:
            issuer = issuer.rstrip("/") + "/"
            if not issuer.startswith("https://"):
                raise ValueError("AUTH0_ISSUER must use https")
            if domain and issuer != f"https://{domain}/":
                raise ValueError("AUTH0_ISSUER must match AUTH0_DOMAIN")
        elif domain:
            issuer = f"https://{domain}/"
        self.auth0_issuer = issuer

        if self.auth_test_mode and self.app_env != "test":
            raise ValueError("AUTH_TEST_MODE is only allowed when APP_ENV=test")
        if self.auth_test_mode:
            secret = self.auth_test_secret.get_secret_value()
            if len(secret) < 32:
                raise ValueError("AUTH_TEST_SECRET must be at least 32 characters")
        if self.app_env in {"staging", "production"}:
            if self.debug:
                raise ValueError("DEBUG must be false outside local/test")
            if not self.token_encryption_key.get_secret_value():
                raise ValueError("TOKEN_ENCRYPTION_KEY is required outside local/test")
            if not self.auth0_domain or not self.auth0_audience:
                raise ValueError("AUTH0_DOMAIN and AUTH0_AUDIENCE are required outside local/test")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

import base64

import pytest
from app.config import Settings
from pydantic import ValidationError

VALID_KEY = base64.b64encode(b"k" * 32).decode()


def test_domain_and_issuer_are_normalized() -> None:
    settings = Settings(
        _env_file=None,
        auth0_domain="HTTPS://Tenant.Example/",
        auth0_issuer="",
        auth0_audience="https://api.example",
    )

    assert settings.auth0_domain == "tenant.example"
    assert settings.auth0_issuer == "https://tenant.example/"
    assert settings.auth0_jwks_url == "https://tenant.example/.well-known/jwks.json"


def test_issuer_must_match_domain() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            auth0_domain="tenant.example",
            auth0_issuer="https://other.example/",
        )


def test_test_mode_is_forbidden_outside_test_environment() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            auth_test_mode=True,
            auth_test_secret="x" * 32,
            auth0_domain="tenant.example",
            auth0_audience="https://api.example",
            token_encryption_key=VALID_KEY,
        )


def test_test_mode_requires_a_long_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="test",
            auth_test_mode=True,
            auth_test_secret="too-short",
        )


def test_production_requires_auth0_configuration() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            token_encryption_key=VALID_KEY,
            auth0_domain="",
            auth0_audience="",
        )


def test_production_requires_https_issuer() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            token_encryption_key=VALID_KEY,
            auth0_domain="tenant.example",
            auth0_issuer="http://tenant.example/",
            auth0_audience="https://api.example",
        )


def test_token_encryption_key_must_be_base64_32_bytes() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, token_encryption_key="not-base64!!")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, token_encryption_key=base64.b64encode(b"short").decode())


def test_token_key_version_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, token_key_version=0)


def test_previous_token_keys_are_validated_for_rotation() -> None:
    old_key = base64.b64encode(b"o" * 32).decode()
    settings = Settings(
        _env_file=None,
        token_encryption_key=VALID_KEY,
        token_key_version=2,
        token_encryption_previous_keys={1: old_key},
    )
    assert set(settings.token_encryption_previous_keys) == {1}
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            token_encryption_previous_keys={0: old_key},
        )
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            token_encryption_previous_keys={1: "not-a-key"},
        )

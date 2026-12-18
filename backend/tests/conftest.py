from collections.abc import Iterator

import pytest
from app.auth.dependencies import get_token_verifier
from app.auth.verifier import TestTokenVerifier
from app.core.crypto import TokenCipher
from app.core.rate_limit import SlidingWindowRateLimiter
from app.db.session import database_health
from app.main import create_app
from app.services.advice_service import (
    get_advice_clock,
    get_advice_model,
    get_advice_rate_limiter,
    get_advice_store,
)
from app.services.plaid_service import (
    get_plaid_gateway,
    get_plaid_rate_limiter,
    get_plaid_store,
    get_token_cipher,
)
from app.services.plaid_webhooks import get_webhook_key_cache
from app.services.spending_cache import SpendingCache
from app.services.spending_service import (
    get_spending_cache,
    get_spending_clock,
    get_spending_store,
)
from app.services.users import get_user_store
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.advice_helpers import FakeAdviceModel, InMemoryAdviceStore
from tests.auth_helpers import TEST_AUDIENCE, TEST_ISSUER, TEST_SECRET, InMemoryUserStore
from tests.plaid_helpers import TEST_TOKEN_KEY, FakePlaidGateway, InMemoryPlaidStore
from tests.spending_helpers import FIXED_NOW, InMemorySpendingStore


@pytest.fixture
def app() -> Iterator[FastAPI]:
    application = create_app()
    application.dependency_overrides[database_health] = lambda: True
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def user_store() -> InMemoryUserStore:
    return InMemoryUserStore()


@pytest.fixture
def test_verifier() -> TestTokenVerifier:
    return TestTokenVerifier(
        secret=TEST_SECRET,
        issuer=TEST_ISSUER,
        audience=TEST_AUDIENCE,
    )


@pytest.fixture
def auth_app(
    app: FastAPI,
    test_verifier: TestTokenVerifier,
    user_store: InMemoryUserStore,
) -> FastAPI:
    app.dependency_overrides[get_token_verifier] = lambda: test_verifier
    app.dependency_overrides[get_user_store] = lambda: user_store
    return app


@pytest.fixture
def auth_client(auth_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(auth_app) as test_client:
        yield test_client


@pytest.fixture
def plaid_store() -> InMemoryPlaidStore:
    return InMemoryPlaidStore()


@pytest.fixture
def plaid_gateway() -> FakePlaidGateway:
    return FakePlaidGateway()


@pytest.fixture
def token_cipher() -> TokenCipher:
    return TokenCipher.from_base64(TEST_TOKEN_KEY, key_version=1)


@pytest.fixture
def spending_store() -> InMemorySpendingStore:
    return InMemorySpendingStore()


@pytest.fixture
def spending_cache() -> SpendingCache:
    return SpendingCache()


@pytest.fixture
def plaid_rate_limiter() -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter()


@pytest.fixture
def plaid_app(
    auth_app: FastAPI,
    plaid_store: InMemoryPlaidStore,
    plaid_gateway: FakePlaidGateway,
    token_cipher: TokenCipher,
    spending_store: InMemorySpendingStore,
    spending_cache: SpendingCache,
    plaid_rate_limiter: SlidingWindowRateLimiter,
) -> FastAPI:
    auth_app.dependency_overrides[get_plaid_store] = lambda: plaid_store
    auth_app.dependency_overrides[get_plaid_gateway] = lambda: plaid_gateway
    auth_app.dependency_overrides[get_token_cipher] = lambda: token_cipher
    auth_app.dependency_overrides[get_plaid_rate_limiter] = lambda: plaid_rate_limiter
    auth_app.dependency_overrides[get_spending_store] = lambda: spending_store
    auth_app.dependency_overrides[get_spending_cache] = lambda: spending_cache
    auth_app.dependency_overrides[get_spending_clock] = lambda: lambda: FIXED_NOW
    get_webhook_key_cache.cache_clear()
    return auth_app


@pytest.fixture
def plaid_client(plaid_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(plaid_app) as test_client:
        yield test_client


@pytest.fixture
def spending_client(plaid_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(plaid_app) as test_client:
        yield test_client


@pytest.fixture
def advice_store() -> InMemoryAdviceStore:
    return InMemoryAdviceStore()


@pytest.fixture
def advice_model() -> FakeAdviceModel:
    return FakeAdviceModel()


@pytest.fixture
def advice_rate_limiter() -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter()


@pytest.fixture
def advice_app(
    plaid_app: FastAPI,
    advice_store: InMemoryAdviceStore,
    advice_model: FakeAdviceModel,
    advice_rate_limiter: SlidingWindowRateLimiter,
) -> FastAPI:
    plaid_app.dependency_overrides[get_advice_store] = lambda: advice_store
    plaid_app.dependency_overrides[get_advice_model] = lambda: advice_model
    plaid_app.dependency_overrides[get_advice_rate_limiter] = lambda: advice_rate_limiter
    plaid_app.dependency_overrides[get_advice_clock] = lambda: lambda: FIXED_NOW
    return plaid_app


@pytest.fixture
def advice_client(advice_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(advice_app) as test_client:
        yield test_client

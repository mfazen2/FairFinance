"""Test-only helpers for signing tokens and storing users in memory."""

import time
import uuid
from datetime import UTC, datetime
from typing import Any

import jwt
from app.services.users import LocalUser

TEST_ISSUER = "https://test.local/"
TEST_AUDIENCE = "finance-dashboard-test"
TEST_SECRET = "test-only-secret-that-is-long-enough-for-hs256"


class InMemoryUserStore:
    def __init__(self) -> None:
        self.users: dict[str, LocalUser] = {}
        self.create_count = 0

    async def get_or_create(self, auth0_sub: str) -> LocalUser:
        existing = self.users.get(auth0_sub)
        if existing is not None:
            return existing

        user = LocalUser(
            id=uuid.uuid4(),
            auth0_sub=auth0_sub,
            created_at=datetime.now(UTC),
        )
        self.users[auth0_sub] = user
        self.create_count += 1
        return user


def make_access_token(
    *,
    sub: str = "auth0|test-user",
    scopes: tuple[str, ...] = ("read:spending",),
    issuer: str = TEST_ISSUER,
    audience: str = TEST_AUDIENCE,
    expires_in: int = 3600,
    secret: str = TEST_SECRET,
    algorithm: str = "HS256",
    extra_claims: dict[str, Any] | None = None,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + expires_in,
        "scope": " ".join(scopes),
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, secret, algorithm=algorithm)


def auth_header(**kwargs: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_access_token(**kwargs)}"}

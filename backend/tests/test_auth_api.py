import logging
import uuid
from datetime import datetime

import pytest
from app.auth.dependencies import get_token_verifier
from app.auth.verifier import UnconfiguredTokenVerifier
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_helpers import InMemoryUserStore, auth_header, make_access_token


def test_missing_token_returns_401_with_challenge(auth_client: TestClient) -> None:
    response = auth_client.get("/v1/me")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "unauthorized"


def test_valid_token_returns_minimal_profile(
    auth_client: TestClient, user_store: InMemoryUserStore
) -> None:
    token = make_access_token()
    response = auth_client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert set(response.json()) == {"id", "created_at"}
    assert response.headers["Cache-Control"] == "no-store"
    assert token not in response.text
    assert user_store.create_count == 1

    user = user_store.users["auth0|test-user"]
    assert uuid.UUID(response.json()["id"]) == user.id
    assert datetime.fromisoformat(response.json()["created_at"]) == user.created_at
    assert "email" not in response.text


def test_repeated_requests_provision_one_user(
    auth_client: TestClient, user_store: InMemoryUserStore
) -> None:
    headers = auth_header()

    first = auth_client.get("/v1/me", headers=headers)
    second = auth_client.get("/v1/me", headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert user_store.create_count == 1


def test_distinct_subjects_get_distinct_local_users(
    auth_client: TestClient, user_store: InMemoryUserStore
) -> None:
    first = auth_client.get("/v1/me", headers=auth_header(sub="auth0|user-a"))
    second = auth_client.get("/v1/me", headers=auth_header(sub="auth0|user-b"))

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["id"] != second.json()["id"]
    assert user_store.create_count == 2


def test_spoofed_user_id_is_ignored(auth_client: TestClient, user_store: InMemoryUserStore) -> None:
    auth_client.get("/v1/me", headers=auth_header(sub="auth0|user-b"))
    other_user = user_store.users["auth0|user-b"]

    response = auth_client.get(
        f"/v1/me?user_id={other_user.id}",
        headers=auth_header(sub="auth0|user-a"),
    )

    assert response.status_code == 200
    assert response.json()["id"] != str(other_user.id)
    assert response.json()["id"] == str(user_store.users["auth0|user-a"].id)


def test_missing_scope_returns_403_before_provisioning(
    auth_client: TestClient, user_store: InMemoryUserStore
) -> None:
    response = auth_client.get("/v1/me", headers=auth_header(scopes=("write:advice",)))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert user_store.create_count == 0


def test_permissions_claim_can_grant_scope(auth_client: TestClient) -> None:
    token = make_access_token(scopes=(), extra_claims={"permissions": ["read:spending"]})

    response = auth_client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200


def test_expired_token_returns_401(auth_client: TestClient) -> None:
    response = auth_client.get("/v1/me", headers=auth_header(expires_in=-60))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_wrong_audience_returns_401(auth_client: TestClient) -> None:
    response = auth_client.get("/v1/me", headers=auth_header(audience="other-api"))

    assert response.status_code == 401


def test_wrong_issuer_returns_401(auth_client: TestClient) -> None:
    response = auth_client.get("/v1/me", headers=auth_header(issuer="https://attacker.example/"))

    assert response.status_code == 401


def test_bad_signature_returns_401(auth_client: TestClient) -> None:
    response = auth_client.get(
        "/v1/me", headers=auth_header(secret="wrong-secret-that-is-also-long-enough")
    )

    assert response.status_code == 401


def test_malformed_token_returns_401_without_echoing_it(auth_client: TestClient) -> None:
    token = "not-a-jwt-secret-value"
    response = auth_client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert token not in response.text


def test_rejected_token_is_not_logged(
    auth_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    token = "do-not-log-this-token-value"

    with caplog.at_level(logging.INFO):
        response = auth_client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert token not in caplog.text


def test_unconfigured_auth_fails_closed_with_503(
    auth_app: FastAPI, user_store: InMemoryUserStore
) -> None:
    auth_app.dependency_overrides[get_token_verifier] = lambda: UnconfiguredTokenVerifier()

    with TestClient(auth_app) as client:
        response = client.get("/v1/me", headers=auth_header())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert user_store.create_count == 0

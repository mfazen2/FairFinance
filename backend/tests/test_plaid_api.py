import dataclasses
import logging
import uuid

import pytest
from app.core.crypto import EncryptedToken, token_aad
from app.services.plaid_sdk import PlaidGatewayError, UnavailablePlaidGateway
from app.services.plaid_service import get_plaid_gateway
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_helpers import InMemoryUserStore, auth_header
from tests.plaid_helpers import (
    TEST_ACCESS_TOKEN,
    TEST_INSTITUTION_ID,
    TEST_INSTITUTION_NAME,
    TEST_LINK_TOKEN,
    TEST_PLAID_ITEM_ID,
    TEST_PUBLIC_TOKEN,
    FakePlaidGateway,
    InMemoryPlaidStore,
)

CONNECT_SCOPES = ("read:spending", "write:connections")


def _headers(sub: str = "auth0|alice", scopes: tuple[str, ...] = CONNECT_SCOPES) -> dict[str, str]:
    return auth_header(sub=sub, scopes=scopes)


def _exchange(client: TestClient, sub: str = "auth0|alice", token: str = TEST_PUBLIC_TOKEN) -> dict:
    response = client.post(
        "/v1/plaid/exchange",
        json={"public_token": token},
        headers=_headers(sub),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_plaid_routes_require_auth_and_scopes(plaid_client: TestClient) -> None:
    assert plaid_client.post("/v1/plaid/link-token", json={"mode": "connect"}).status_code == 401
    assert plaid_client.post("/v1/plaid/exchange", json={"public_token": "x"}).status_code == 401
    assert plaid_client.get("/v1/plaid/items").status_code == 401
    assert plaid_client.delete(f"/v1/plaid/items/{uuid.uuid4()}").status_code == 401


def test_missing_scope_is_forbidden_before_provisioning(
    plaid_client: TestClient, user_store: InMemoryUserStore
) -> None:
    response = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "connect"},
        headers=_headers(scopes=("read:spending",)),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert user_store.create_count == 0

    response = plaid_client.get(
        "/v1/plaid/items",
        headers=_headers(scopes=("write:connections",)),
    )
    assert response.status_code == 403
    assert user_store.create_count == 0


def test_connect_link_token_response_hides_server_side_token(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    user_store: InMemoryUserStore,
) -> None:
    response = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "connect"},
        headers=_headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["link_token"] == TEST_LINK_TOKEN
    assert set(body) == {"link_token", "expiration"}
    assert response.headers["Cache-Control"] == "no-store"
    user = user_store.users["auth0|alice"]
    name, call = plaid_gateway.calls[-1]
    assert name == "create_link_token"
    assert call["client_user_id"] == str(user.id)
    assert call["mode"] == "connect"
    assert call["access_token"] is None
    assert TEST_ACCESS_TOKEN not in response.text


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "connect", "item_id": str(uuid.uuid4())},
        {"mode": "update"},
        {"mode": "update", "item_id": "not-a-uuid"},
        {"mode": "something-else"},
        {},
    ],
)
def test_link_token_payload_validation(plaid_client: TestClient, payload: dict) -> None:
    response = plaid_client.post("/v1/plaid/link-token", json=payload, headers=_headers())

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert all(set(field) == {"location", "message", "type"} for field in error["fields"])


def test_exchange_encrypts_token_and_returns_minimal_summary(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
    token_cipher,
    user_store: InMemoryUserStore,
) -> None:
    response = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == {"item_id", "institution_name", "status"}
    assert body["institution_name"] == TEST_INSTITUTION_NAME
    assert body["status"] == "active"
    item_id = uuid.UUID(body["item_id"])
    assert item_id in plaid_store.items
    assert TEST_ACCESS_TOKEN not in response.text
    assert TEST_PUBLIC_TOKEN not in response.text
    assert TEST_PLAID_ITEM_ID not in response.text

    stored = plaid_store.items[item_id]
    user = user_store.users["auth0|alice"]
    assert stored.user_id == user.id
    assert stored.plaid_item_id == TEST_PLAID_ITEM_ID
    assert stored.institution_id == TEST_INSTITUTION_ID
    assert TEST_ACCESS_TOKEN.encode() not in stored.token.ciphertext
    assert stored.token.key_version == 1
    assert (
        token_cipher.decrypt(stored.token, aad=token_aad(user.id, TEST_PLAID_ITEM_ID))
        == TEST_ACCESS_TOKEN
    )
    assert plaid_gateway.call_names() == [
        "exchange_public_token",
        "get_item_institution_id",
        "get_institution_name",
    ]


def test_exchange_cleans_up_when_item_lookup_fails(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
) -> None:
    plaid_gateway.errors["get_item_institution_id"] = PlaidGatewayError("reauth_required")

    response = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "reauth_required"
    assert plaid_store.items == {}
    remove_calls = [call for name, call in plaid_gateway.calls if name == "remove_item"]
    assert len(remove_calls) == 1
    assert remove_calls[0]["access_token"] == TEST_ACCESS_TOKEN


def test_exchange_succeeds_when_institution_name_lookup_fails(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    plaid_gateway.errors["get_institution_name"] = PlaidGatewayError("connection_error")

    response = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.json()["institution_name"] is None


def test_duplicate_item_exchange_returns_conflict(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
) -> None:
    _exchange(plaid_client)
    response = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": "public-token-duplicate"},
        headers=_headers(),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_connected"
    assert len(plaid_store.items) == 1


def test_list_items_resolves_names_on_demand_without_tokens(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    created = _exchange(plaid_client)

    response = plaid_client.get("/v1/plaid/items", headers=_headers())

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert set(item) == {
        "item_id",
        "institution_name",
        "status",
        "created_at",
        "last_synced_at",
    }
    assert item["item_id"] == created["item_id"]
    assert item["institution_name"] == TEST_INSTITUTION_NAME
    assert item["status"] == "active"
    assert item["last_synced_at"] is None
    assert "key" not in item
    assert TEST_ACCESS_TOKEN not in response.text
    assert TEST_PLAID_ITEM_ID not in response.text
    assert TEST_ACCESS_TOKEN not in response.text


def test_list_items_degrades_name_lookup_failure(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    _exchange(plaid_client)
    plaid_gateway.errors["get_institution_name"] = PlaidGatewayError("connection_error")

    response = plaid_client.get("/v1/plaid/items", headers=_headers())

    assert response.status_code == 200
    assert response.json()["items"][0]["institution_name"] is None


def test_update_link_token_uses_decrypted_access_token_server_side(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    created = _exchange(plaid_client)

    response = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "update", "item_id": created["item_id"]},
        headers=_headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["link_token"] == TEST_LINK_TOKEN
    assert set(body) == {"link_token", "expiration"}
    assert TEST_ACCESS_TOKEN not in response.text
    name, call = plaid_gateway.calls[-1]
    assert name == "create_link_token"
    assert call["mode"] == "update"
    assert call["access_token"] == TEST_ACCESS_TOKEN


def test_cross_user_item_access_returns_404(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
) -> None:
    created = _exchange(plaid_client, sub="auth0|alice")
    item_id = created["item_id"]
    calls_before = len(plaid_gateway.calls)

    list_bob = plaid_client.get("/v1/plaid/items", headers=_headers(sub="auth0|bob"))
    update_bob = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "update", "item_id": item_id},
        headers=_headers(sub="auth0|bob"),
    )
    delete_bob = plaid_client.delete(
        f"/v1/plaid/items/{item_id}",
        headers=_headers(sub="auth0|bob"),
    )

    assert list_bob.status_code == 200
    assert list_bob.json() == {"items": []}
    assert update_bob.status_code == 404
    assert update_bob.json()["error"]["code"] == "not_found"
    assert delete_bob.status_code == 404
    assert delete_bob.json()["error"]["code"] == "not_found"
    assert uuid.UUID(item_id) in plaid_store.items
    assert len(plaid_gateway.calls) == calls_before


def test_disconnect_revokes_item_and_deletes_local_token(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
) -> None:
    created = _exchange(plaid_client)

    response = plaid_client.delete(
        f"/v1/plaid/items/{created['item_id']}",
        headers=_headers(),
    )

    assert response.status_code == 204
    assert response.content == b""
    assert plaid_store.items == {}
    remove_calls = [call for name, call in plaid_gateway.calls if name == "remove_item"]
    assert len(remove_calls) == 1
    assert remove_calls[0]["access_token"] == TEST_ACCESS_TOKEN
    listed = plaid_client.get("/v1/plaid/items", headers=_headers())
    assert listed.json() == {"items": []}


def test_disconnect_deletes_local_item_when_plaid_revoke_fails(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
) -> None:
    created = _exchange(plaid_client)
    plaid_gateway.errors["remove_item"] = PlaidGatewayError("connection_error")

    response = plaid_client.delete(
        f"/v1/plaid/items/{created['item_id']}",
        headers=_headers(),
    )

    assert response.status_code == 204
    assert plaid_store.items == {}


def test_disconnect_deletes_local_item_when_ciphertext_is_tampered(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
) -> None:
    created = _exchange(plaid_client)
    item_id = uuid.UUID(created["item_id"])
    record = plaid_store.items[item_id]
    tampered = bytearray(record.token.ciphertext)
    tampered[0] ^= 0x01
    plaid_store.items[item_id] = dataclasses.replace(
        record,
        token=EncryptedToken(
            ciphertext=bytes(tampered),
            nonce=record.token.nonce,
            key_version=record.token.key_version,
        ),
    )
    calls_before = len(plaid_gateway.calls)

    response = plaid_client.delete(f"/v1/plaid/items/{item_id}", headers=_headers())

    assert response.status_code == 204
    assert plaid_store.items == {}
    assert len(plaid_gateway.calls) == calls_before


def test_disconnect_rejects_non_uuid(plaid_client: TestClient) -> None:
    response = plaid_client.delete("/v1/plaid/items/not-a-uuid", headers=_headers())

    assert response.status_code == 422


def test_update_link_token_with_tampered_stored_token_fails_safely(
    plaid_client: TestClient,
    plaid_store: InMemoryPlaidStore,
) -> None:
    created = _exchange(plaid_client)
    item_id = uuid.UUID(created["item_id"])
    record = plaid_store.items[item_id]
    plaid_store.items[item_id] = dataclasses.replace(
        record,
        token=dataclasses.replace(record.token, nonce=b"0" * 12),
    )

    response = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "update", "item_id": created["item_id"]},
        headers=_headers(),
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert TEST_ACCESS_TOKEN not in response.text


@pytest.mark.parametrize(
    ("kind", "expected_status", "expected_retry_after"),
    [
        ("reauth_required", 409, None),
        ("connection_error", 503, None),
        ("rate_limited", 429, "60"),
        ("unsupported_currency", 422, None),
    ],
)
def test_plaid_errors_map_to_safe_api_codes(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    kind: str,
    expected_status: int,
    expected_retry_after: str | None,
) -> None:
    plaid_gateway.errors["exchange_public_token"] = PlaidGatewayError(kind)

    response = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(),
    )

    assert response.status_code == expected_status
    error = response.json()["error"]
    assert error["code"] == kind
    assert error["message"]
    assert "sensitive" not in response.text
    if expected_retry_after is None:
        assert "Retry-After" not in response.headers
    else:
        assert response.headers["Retry-After"] == expected_retry_after


def test_unconfigured_plaid_returns_503_without_leaking(
    plaid_app: FastAPI, plaid_client: TestClient
) -> None:
    plaid_app.dependency_overrides[get_plaid_gateway] = lambda: UnavailablePlaidGateway()

    response = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "connect"},
        headers=_headers(),
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"


def test_tokens_never_appear_in_logs(
    plaid_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        created = _exchange(plaid_client)
        plaid_client.post(
            "/v1/plaid/link-token",
            json={"mode": "update", "item_id": created["item_id"]},
            headers=_headers(),
        )
        plaid_client.get("/v1/plaid/items", headers=_headers())
        plaid_client.delete(f"/v1/plaid/items/{created['item_id']}", headers=_headers())

    assert TEST_ACCESS_TOKEN not in caplog.text
    assert TEST_PUBLIC_TOKEN not in caplog.text
    assert TEST_PLAID_ITEM_ID not in caplog.text


def test_link_token_is_rate_limited_per_user(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    for _ in range(10):
        response = plaid_client.post(
            "/v1/plaid/link-token",
            json={"mode": "connect"},
            headers=_headers(),
        )
        assert response.status_code == 200

    calls_before = len(plaid_gateway.calls)
    limited = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "connect"},
        headers=_headers(),
    )

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["Cache-Control"] == "no-store"
    assert len(plaid_gateway.calls) == calls_before

    other_user = plaid_client.post(
        "/v1/plaid/link-token",
        json={"mode": "connect"},
        headers=_headers(sub="auth0|bob"),
    )
    assert other_user.status_code == 200


def test_exchange_is_rate_limited_per_user(
    plaid_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    for _ in range(10):
        response = plaid_client.post(
            "/v1/plaid/exchange",
            json={"public_token": TEST_PUBLIC_TOKEN},
            headers=_headers(),
        )
        assert response.status_code in {200, 409}

    exchange_calls_before = plaid_gateway.call_names().count("exchange_public_token")
    limited = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(),
    )

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    assert plaid_gateway.call_names().count("exchange_public_token") == exchange_calls_before

    other_user = plaid_client.post(
        "/v1/plaid/exchange",
        json={"public_token": TEST_PUBLIC_TOKEN},
        headers=_headers(sub="auth0|bob"),
    )
    assert other_user.status_code in {200, 409}


def test_list_items_reports_last_synced_at_after_refresh(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
) -> None:
    created = _exchange(spending_client)
    refresh = spending_client.post(
        "/v1/spending/refresh",
        headers=_headers(scopes=("read:spending", "write:spending", "write:connections")),
    )
    assert refresh.status_code == 200

    response = spending_client.get("/v1/plaid/items", headers=_headers())

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["item_id"] == created["item_id"]
    assert item["last_synced_at"] is not None
    assert plaid_gateway.call_names().count("sync_transactions") == 1


def test_sensitive_data_filter_scrubs_plaid_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.core.logging import SensitiveDataFilter

    logger = logging.getLogger("test.plaid.scrub")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        "leaked access-sandbox-secret public-sandbox-secret link-sandbox-secret",
        (),
        None,
    )
    assert SensitiveDataFilter().filter(record) is True
    assert "access-sandbox-secret" not in record.msg
    assert "public-sandbox-secret" not in record.msg
    assert "link-sandbox-secret" not in record.msg

    formatted_args = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        2,
        "upstream rejected token %s with Authorization: %s",
        ("access-sandbox-arg-secret", "Bearer abc.def.ghi"),
        None,
    )
    assert SensitiveDataFilter().filter(formatted_args) is True
    assert "access-sandbox-arg-secret" not in formatted_args.getMessage()
    assert "abc.def.ghi" not in formatted_args.getMessage()

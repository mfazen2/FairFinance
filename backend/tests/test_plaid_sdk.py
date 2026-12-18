import json
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from app.services.plaid_sdk import (
    PlaidGatewayError,
    PlaidNotConfiguredError,
    PlaidSdkGateway,
    UnavailablePlaidGateway,
    classify_plaid_error,
)
from plaid import ApiException

SENSITIVE_PLAID_MESSAGE = "sensitive plaid detail that must not leak"


class FakePlaidApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []
        self.exceptions: dict[str, Exception] = {}
        self.responses: dict[str, Any] = {}
        self.thread_ids: list[int] = []

    def _handle(self, name: str, request: Any, **kwargs: Any) -> Any:
        self.calls.append((name, request, kwargs))
        self.thread_ids.append(threading.get_ident())
        error = self.exceptions.get(name)
        if error is not None:
            raise error
        return self.responses[name]

    def link_token_create(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("link_token_create", request, **kwargs)

    def item_public_token_exchange(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("item_public_token_exchange", request, **kwargs)

    def item_get(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("item_get", request, **kwargs)

    def institutions_get_by_id(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("institutions_get_by_id", request, **kwargs)

    def item_remove(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("item_remove", request, **kwargs)

    def webhook_verification_key_get(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("webhook_verification_key_get", request, **kwargs)


def _gateway() -> tuple[PlaidSdkGateway, FakePlaidApi]:
    gateway = PlaidSdkGateway(
        client_id="test-client-id",
        secret="test-plaid-secret",
        env="sandbox",
    )
    fake_api = FakePlaidApi()
    gateway._client = fake_api  # type: ignore[assignment]
    return gateway, fake_api


def _api_exception(status: int, code: str) -> ApiException:
    body = json.dumps(
        {
            "error_type": "API_ERROR",
            "error_code": code,
            "error_message": SENSITIVE_PLAID_MESSAGE,
            "display_message": SENSITIVE_PLAID_MESSAGE,
            "request_id": "plaid-request-123",
        }
    )
    return ApiException(status=status, reason="Bad Request", http_resp=_FakeHttpResp(status, body))


class _FakeHttpResp:
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.reason = "Bad Request"
        self.data = body

    def getheaders(self) -> dict[str, str]:
        return {}


async def test_connect_link_token_request_uses_transactions_only() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["link_token_create"] = SimpleNamespace(
        link_token="link-sandbox-created",
        expiration=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
    )

    result = await gateway.create_link_token(
        client_user_id="local-user-id",
        mode="connect",
        access_token=None,
        client_name="Finance Dashboard",
        webhook_url="https://api.example/v1/webhooks/plaid",
        redirect_uri="http://localhost:5173/plaid-oauth",
    )

    assert result.link_token == "link-sandbox-created"
    assert result.expiration == datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    name, request, kwargs = fake_api.calls[0]
    assert name == "link_token_create"
    payload = request.to_dict()
    assert payload["client_name"] == "Finance Dashboard"
    assert payload["language"] == "en"
    assert payload["country_codes"] == ["US"]
    assert payload["user"] == {"client_user_id": "local-user-id"}
    assert payload["products"] == ["transactions"]
    assert payload["transactions"] == {"days_requested": 180}
    assert payload["webhook"] == "https://api.example/v1/webhooks/plaid"
    assert payload["redirect_uri"] == "http://localhost:5173/plaid-oauth"
    assert "access_token" not in payload
    assert kwargs["_request_timeout"] == 20.0


async def test_update_link_token_request_includes_access_token_server_side() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["link_token_create"] = SimpleNamespace(
        link_token="link-sandbox-update",
        expiration=None,
    )

    await gateway.create_link_token(
        client_user_id="local-user-id",
        mode="update",
        access_token="access-sandbox-existing",
        client_name="Finance Dashboard",
        webhook_url="",
        redirect_uri="",
    )

    payload = fake_api.calls[0][1].to_dict()
    assert payload["access_token"] == "access-sandbox-existing"
    assert payload["update"] == {"reauthorization_enabled": True}
    assert "products" not in payload
    assert "transactions" not in payload
    assert "webhook" not in payload
    assert "redirect_uri" not in payload


async def test_sdk_calls_run_in_worker_thread() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["link_token_create"] = SimpleNamespace(link_token="link-sandbox-x")
    main_thread = threading.get_ident()

    await gateway.create_link_token(
        client_user_id="local-user-id",
        mode="connect",
        access_token=None,
        client_name="Finance Dashboard",
        webhook_url="",
        redirect_uri="",
    )

    assert fake_api.thread_ids
    assert all(thread_id != main_thread for thread_id in fake_api.thread_ids)


async def test_exchange_and_item_get_return_only_needed_fields() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["item_public_token_exchange"] = SimpleNamespace(
        access_token="access-sandbox-exchanged",
        item_id="item-sandbox-exchanged",
        request_id="ignored-request-id",
    )
    fake_api.responses["item_get"] = SimpleNamespace(
        item=SimpleNamespace(
            item_id="item-sandbox-exchanged",
            institution_id="ins_109508",
            institution_name="Should not be used",
            webhook="https://ignored.example",
        ),
        request_id="ignored-request-id",
    )

    exchanged = await gateway.exchange_public_token("public-sandbox-token")
    institution_id = await gateway.get_item_institution_id(exchanged.access_token)

    assert exchanged.access_token == "access-sandbox-exchanged"
    assert exchanged.plaid_item_id == "item-sandbox-exchanged"
    assert "access-sandbox-exchanged" not in repr(exchanged)
    assert "item-sandbox-exchanged" not in repr(exchanged)
    assert institution_id == "ins_109508"
    exchange_request = fake_api.calls[0][1]
    assert exchange_request.to_dict() == {"public_token": "public-sandbox-token"}
    item_get_request = fake_api.calls[1][1]
    assert item_get_request.to_dict() == {"access_token": "access-sandbox-exchanged"}


async def test_institution_lookup_remove_and_webhook_key() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["institutions_get_by_id"] = SimpleNamespace(
        institution=SimpleNamespace(institution_id="ins_109508", name="First Platypus Bank")
    )
    fake_api.responses["item_remove"] = SimpleNamespace(request_id="ignored")
    fake_api.responses["webhook_verification_key_get"] = SimpleNamespace(
        key=SimpleNamespace(to_dict=lambda: {"kty": "EC", "kid": "kid-1"})
    )

    name = await gateway.get_institution_name("ins_109508")
    await gateway.remove_item("access-sandbox-token")
    key = await gateway.get_webhook_verification_key("kid-1")

    assert name == "First Platypus Bank"
    assert key == {"kty": "EC", "kid": "kid-1"}
    institution_request = fake_api.calls[0][1]
    assert institution_request.to_dict() == {
        "institution_id": "ins_109508",
        "country_codes": ["US"],
    }
    assert fake_api.calls[1][1].to_dict() == {"access_token": "access-sandbox-token"}
    assert fake_api.calls[2][1].to_dict() == {"key_id": "kid-1"}


@pytest.mark.parametrize(
    ("status", "error_code", "expected"),
    [
        (400, "ITEM_LOGIN_REQUIRED", "reauth_required"),
        (400, "INVALID_CREDENTIALS", "reauth_required"),
        (429, "RATE_LIMIT_EXCEEDED", "rate_limited"),
        (400, "RATE_LIMIT_EXCEEDED", "rate_limited"),
        (400, "INVALID_CURRENCY", "unsupported_currency"),
        (400, "UNSUPPORTED_CURRENCY", "unsupported_currency"),
        (500, "INTERNAL_SERVER_ERROR", "connection_error"),
        (400, "INVALID_PUBLIC_TOKEN", "connection_error"),
    ],
)
async def test_plaid_api_errors_are_mapped_to_safe_kinds(
    status: int, error_code: str, expected: str
) -> None:
    gateway, fake_api = _gateway()
    fake_api.exceptions["item_public_token_exchange"] = _api_exception(status, error_code)

    with pytest.raises(PlaidGatewayError) as exc_info:
        await gateway.exchange_public_token("public-sandbox-token")

    assert exc_info.value.kind == expected
    assert SENSITIVE_PLAID_MESSAGE not in str(exc_info.value)
    assert "plaid-request-123" not in str(exc_info.value)


async def test_network_failure_is_mapped_without_leaking_details() -> None:
    gateway, fake_api = _gateway()
    fake_api.exceptions["item_remove"] = RuntimeError(SENSITIVE_PLAID_MESSAGE)

    with pytest.raises(PlaidGatewayError) as exc_info:
        await gateway.remove_item("access-sandbox-token")

    assert exc_info.value.kind == "connection_error"
    assert SENSITIVE_PLAID_MESSAGE not in str(exc_info.value)


def test_unconfigured_gateway_fails_closed() -> None:
    with pytest.raises(PlaidNotConfiguredError):
        PlaidSdkGateway(client_id="", secret="", env="sandbox")


async def test_unavailable_gateway_raises_not_configured() -> None:
    gateway = UnavailablePlaidGateway()
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.create_link_token(
            client_user_id="u",
            mode="connect",
            access_token=None,
            client_name="Finance Dashboard",
            webhook_url="",
            redirect_uri="",
        )
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.exchange_public_token("public-token")
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.get_webhook_verification_key("kid")


def test_error_classification_rate_limit_status_wins() -> None:
    assert classify_plaid_error(429, "SOMETHING_ELSE") == "rate_limited"
    assert classify_plaid_error(None, "") == "connection_error"

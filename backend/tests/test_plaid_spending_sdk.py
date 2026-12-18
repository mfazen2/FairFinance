import json
import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from app.services.plaid_sdk import (
    PlaidGatewayError,
    PlaidNotConfiguredError,
    PlaidSdkGateway,
    RecurringStream,
    SpendTxn,
    UnavailablePlaidGateway,
)
from plaid import ApiException
from plaid.model.recurring_transaction_frequency import RecurringTransactionFrequency

SENSITIVE_MESSAGE = "sensitive plaid detail that must not leak"
DEFAULT_FREQUENCY = RecurringTransactionFrequency("MONTHLY")


class FakeSpendingApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []
        self.responses: dict[str, list[Any]] = {}
        self.exceptions: dict[str, Exception] = {}
        self.thread_ids: list[int] = []

    def _handle(self, name: str, request: Any, **kwargs: Any) -> Any:
        self.calls.append((name, request, kwargs))
        self.thread_ids.append(threading.get_ident())
        error = self.exceptions.get(name)
        if error is not None:
            raise error
        queue = self.responses.get(name, [])
        if len(queue) > 1:
            return queue.pop(0)
        return queue[0]

    def transactions_sync(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("transactions_sync", request, **kwargs)

    def transactions_refresh(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("transactions_refresh", request, **kwargs)

    def transactions_recurring_get(self, request: Any, **kwargs: Any) -> Any:
        return self._handle("transactions_recurring_get", request, **kwargs)


def _gateway() -> tuple[PlaidSdkGateway, FakeSpendingApi]:
    gateway = PlaidSdkGateway(
        client_id="test-client-id",
        secret="test-plaid-secret",
        env="sandbox",
    )
    fake_api = FakeSpendingApi()
    gateway._client = fake_api  # type: ignore[assignment]
    return gateway, fake_api


def _raw_txn(
    txn_id: str = "txn-secret-id",
    *,
    amount: Any = 12.34,
    txn_date: Any = date(2026, 12, 5),
    primary: str | None = "FOOD_AND_DRINK",
    detailed: str | None = "FOOD_AND_DRINK_RESTAURANT",
    confidence: str | None = "HIGH",
    currency: str | None = "USD",
    pending: bool = False,
    category: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        transaction_id=txn_id,
        date=txn_date,
        amount=amount,
        personal_finance_category=SimpleNamespace(
            primary=primary,
            detailed=detailed,
            confidence_level=confidence,
        ),
        iso_currency_code=currency,
        unofficial_currency_code=None,
        pending=pending,
        category=category,
        # Raw fields that must be stripped immediately by the adapter.
        name="Secret Merchant Name",
        merchant_name="Secret Merchant Name",
        original_description="Secret Original Description",
        location=SimpleNamespace(address="Secret Street", city="Secret City"),
        account_id="account-secret-id",
        payment_meta=SimpleNamespace(reference_number="secret-ref"),
        counterparties=[SimpleNamespace(name="Secret Counterparty")],
        logo_url="https://secret.example/logo.png",
        website="https://secret.example",
    )


def _raw_stream(
    stream_id: str = "stream-secret-id",
    *,
    merchant: str | None = "Secret Merchant Name",
    description: str | None = "Secret Description",
    amount: Any = 15.49,
    currency: str | None = "USD",
    frequency: Any = DEFAULT_FREQUENCY,
    is_active: bool = True,
    primary: str | None = "ENTERTAINMENT",
    detailed: str | None = "ENTERTAINMENT_TV_AND_MOVIES",
    confidence: str | None = "HIGH",
    last_date: Any = date(2026, 12, 2),
    category: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        stream_id=stream_id,
        merchant_name=merchant,
        description=description,
        average_amount=SimpleNamespace(amount=amount, iso_currency_code=currency),
        frequency=frequency,
        is_active=is_active,
        personal_finance_category=SimpleNamespace(
            primary=primary,
            detailed=detailed,
            confidence_level=confidence,
        ),
        last_date=last_date,
        category=category,
        # Raw fields that must be stripped immediately.
        account_id="account-secret-id",
        transaction_ids=["txn-secret-1", "txn-secret-2"],
        status="EARLY_DETECTION",
    )


async def test_sync_paginates_from_empty_cursor_and_strips_raw_fields() -> None:
    gateway, fake_api = _gateway()
    first_page = _raw_txn("txn-page-1", amount="25.50", category=["Food and Drink", "Restaurants"])
    second_page = _raw_txn(
        "txn-page-2",
        amount=7,
        txn_date=date(2026, 12, 6),
        primary="RENT_AND_UTILITIES",
        detailed=None,
        confidence=None,
        currency="EUR",
        pending=True,
    )
    fake_api.responses["transactions_sync"] = [
        SimpleNamespace(added=[first_page], has_more=True, next_cursor="cursor-1"),
        SimpleNamespace(added=[second_page], has_more=False, next_cursor="cursor-2"),
    ]

    result = await gateway.sync_transactions("access-sandbox-token")

    assert result.truncated is False
    assert len(result.transactions) == 2
    first, second = result.transactions
    assert isinstance(first, SpendTxn)
    assert first.id == "txn-page-1"
    assert first.date == date(2026, 12, 5)
    assert first.amount == Decimal("25.50")
    assert first.pfc_primary == "FOOD_AND_DRINK"
    assert first.pfc_detailed == "FOOD_AND_DRINK_RESTAURANT"
    assert first.confidence == "HIGH"
    assert first.currency == "USD"
    assert first.pending is False
    assert first.legacy_category == "Restaurants"
    assert second.amount == Decimal("7")
    assert second.pfc_primary == "RENT_AND_UTILITIES"
    assert second.pfc_detailed is None
    assert second.confidence is None
    assert second.currency == "EUR"
    assert second.pending is True

    assert set(first.__dict__) == {
        "id",
        "date",
        "amount",
        "pfc_primary",
        "pfc_detailed",
        "confidence",
        "currency",
        "pending",
        "legacy_category",
    }
    for raw_text in (
        "Secret Merchant Name",
        "Secret Original Description",
        "Secret Street",
        "account-secret-id",
        "secret-ref",
        "Secret Counterparty",
        "secret.example",
        "txn-page-1",
    ):
        assert raw_text not in repr(first)
    assert "txn-page-2" not in repr(second)

    assert [name for name, _, _ in fake_api.calls] == [
        "transactions_sync",
        "transactions_sync",
    ]
    first_payload = fake_api.calls[0][1].to_dict()
    assert first_payload["access_token"] == "access-sandbox-token"
    assert first_payload["count"] == 500
    assert "cursor" not in first_payload
    assert first_payload["options"] == {
        "include_personal_finance_category": True,
        "personal_finance_category_version": "v2",
    }
    second_payload = fake_api.calls[1][1].to_dict()
    assert second_payload["cursor"] == "cursor-1"
    assert second_payload["count"] == 500
    assert fake_api.calls[0][2]["_request_timeout"] == 20.0
    assert all(thread_id != threading.get_ident() for thread_id in fake_api.thread_ids)


async def test_sync_skips_malformed_transactions() -> None:
    gateway, fake_api = _gateway()
    missing_id = _raw_txn()
    del missing_id.transaction_id
    bad_amount = _raw_txn("txn-bad-amount", amount="not-a-number")
    bad_date = _raw_txn("txn-bad-date", txn_date="not-a-date")
    good = _raw_txn("txn-good")
    fake_api.responses["transactions_sync"] = [
        SimpleNamespace(added=[missing_id, bad_amount, bad_date, good], has_more=False)
    ]

    result = await gateway.sync_transactions("access-sandbox-token")

    assert [txn.id for txn in result.transactions] == ["txn-good"]


async def test_sync_caps_at_fifty_pages_and_marks_truncated() -> None:
    gateway, _ = _gateway()

    class RepeatingApi(FakeSpendingApi):
        def transactions_sync(self, request: Any, **kwargs: Any) -> Any:
            self.calls.append(("transactions_sync", request, kwargs))
            payload = request.to_dict()
            index = 0 if "cursor" not in payload else int(payload["cursor"].split("-")[1])
            return SimpleNamespace(
                added=[_raw_txn(f"txn-{index}", amount="1.00")],
                has_more=True,
                next_cursor=f"cursor-{index + 1}",
            )

    fake_api = RepeatingApi()
    gateway._client = fake_api  # type: ignore[assignment]

    result = await gateway.sync_transactions("access-sandbox-token")

    assert result.truncated is True
    assert len(fake_api.calls) == 50
    assert len(result.transactions) == 50
    assert "cursor" not in fake_api.calls[0][1].to_dict()
    assert fake_api.calls[49][1].to_dict()["cursor"] == "cursor-49"


@pytest.mark.parametrize("next_cursor", [None, "", "same-cursor"])
async def test_sync_truncated_when_cursor_is_missing_or_repeats(
    next_cursor: str | None,
) -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["transactions_sync"] = [
        SimpleNamespace(added=[_raw_txn("txn-1")], has_more=True, next_cursor="same-cursor"),
        SimpleNamespace(added=[_raw_txn("txn-2")], has_more=True, next_cursor=next_cursor),
    ]

    result = await gateway.sync_transactions("access-sandbox-token")

    assert result.truncated is True
    assert [txn.id for txn in result.transactions] == ["txn-1", "txn-2"]
    assert len(fake_api.calls) == 2


async def test_refresh_transactions_calls_plaid_refresh() -> None:
    gateway, fake_api = _gateway()
    fake_api.responses["transactions_refresh"] = [SimpleNamespace(request_id="ignored")]

    await gateway.refresh_transactions("access-sandbox-token")

    assert len(fake_api.calls) == 1
    name, request, kwargs = fake_api.calls[0]
    assert name == "transactions_refresh"
    assert request.to_dict() == {"access_token": "access-sandbox-token"}
    assert kwargs["_request_timeout"] == 20.0


async def test_recurring_returns_only_stripped_outflow_streams() -> None:
    gateway, fake_api = _gateway()
    active = _raw_stream("stream-1", frequency=RecurringTransactionFrequency("WEEKLY"))
    inactive = _raw_stream("stream-2", is_active=False)
    description_only = _raw_stream(
        "stream-3",
        merchant=None,
        description="Description Merchant",
        amount=-9.99,
        frequency="BIWEEKLY",
        primary="PERSONAL_CARE",
        detailed="PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS",
        confidence=None,
        category=["Personal Care", "Gym"],
    )
    no_name = _raw_stream(
        "stream-4",
        merchant=None,
        description=None,
        amount=4,
        currency="EUR",
        frequency=None,
    )
    fake_api.responses["transactions_recurring_get"] = [
        SimpleNamespace(
            outflow_streams=[active, inactive, description_only, no_name],
            inflow_streams=[_raw_stream("stream-inflow")],
        )
    ]

    streams = await gateway.get_recurring_transactions("access-sandbox-token")

    assert len(streams) == 4
    assert all(isinstance(stream, RecurringStream) for stream in streams)
    first, second, third, fourth = streams
    assert first.stream_id == "stream-1"
    assert first.merchant == "Secret Merchant Name"
    assert first.amount == Decimal("15.49")
    assert first.currency == "USD"
    assert first.frequency == "WEEKLY"
    assert first.is_active is True
    assert first.pfc_detailed == "ENTERTAINMENT_TV_AND_MOVIES"
    assert first.last_charged == date(2026, 12, 2)
    assert second.stream_id == "stream-2"
    assert second.is_active is False
    assert third.merchant == "Description Merchant"
    assert third.amount == Decimal("9.99")
    assert third.frequency == "BIWEEKLY"
    assert third.confidence is None
    assert third.legacy_category == "Gym"
    assert fourth.merchant == "Unknown"
    assert fourth.frequency == "UNKNOWN"
    assert fourth.currency == "EUR"

    assert set(first.__dict__) == {
        "stream_id",
        "merchant",
        "amount",
        "currency",
        "frequency",
        "is_active",
        "pfc_primary",
        "pfc_detailed",
        "confidence",
        "last_charged",
        "legacy_category",
    }
    for raw_text in (
        "Secret Merchant Name",
        "stream-1",
        "Secret Description",
        "account-secret-id",
        "txn-secret-1",
        "EARLY_DETECTION",
    ):
        assert raw_text not in repr(first)

    request_payload = fake_api.calls[0][1].to_dict()
    assert request_payload["access_token"] == "access-sandbox-token"
    assert request_payload["options"] == {
        "include_personal_finance_category": True,
        "personal_finance_category_version": "v2",
    }


async def test_spending_sdk_errors_map_to_safe_kinds() -> None:
    gateway, fake_api = _gateway()
    body = json.dumps(
        {
            "error_type": "API_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": SENSITIVE_MESSAGE,
            "request_id": "plaid-request-123",
        }
    )
    error = ApiException(status=400, reason="Bad Request", http_resp=_FakeHttpResp(body))
    fake_api.exceptions["transactions_sync"] = error

    with pytest.raises(PlaidGatewayError) as exc_info:
        await gateway.sync_transactions("access-sandbox-token")

    assert exc_info.value.kind == "reauth_required"
    assert SENSITIVE_MESSAGE not in str(exc_info.value)
    assert "plaid-request-123" not in str(exc_info.value)


class _FakeHttpResp:
    def __init__(self, body: str) -> None:
        self.status = 400
        self.reason = "Bad Request"
        self.data = body

    def getheaders(self) -> dict[str, str]:
        return {}


async def test_unavailable_gateway_rejects_spending_calls() -> None:
    gateway = UnavailablePlaidGateway()
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.sync_transactions("token")
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.refresh_transactions("token")
    with pytest.raises(PlaidNotConfiguredError):
        await gateway.get_recurring_transactions("token")

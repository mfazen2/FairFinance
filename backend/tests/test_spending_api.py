import asyncio
import json
import logging
import time
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from app.core.crypto import TokenCipher, token_aad
from app.services.plaid_deps import get_plaid_gateway
from app.services.plaid_sdk import (
    ExchangeResult,
    PlaidGatewayError,
    RecurringStream,
    TransactionSyncResult,
    UnavailablePlaidGateway,
)
from app.services.plaid_store import NewPlaidItem
from app.services.spending_service import (
    RECURRING_NOTE,
    WARNING_NON_USD,
    WARNING_PARTIAL_FAILURE,
    WARNING_REFRESH_PENDING,
)
from app.services.spending_store import SpendingSnapshotRecord
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_helpers import InMemoryUserStore, auth_header
from tests.plaid_helpers import (
    TEST_ACCESS_TOKEN,
    TEST_PLAID_ITEM_ID,
    TEST_PUBLIC_TOKEN,
    FakePlaidGateway,
    InMemoryPlaidStore,
    WebhookSigner,
)
from tests.spending_helpers import (
    FIXED_NOW,
    InMemorySpendingStore,
    make_txn,
)
from tests.test_spending_aggregation import _fixture_transactions

SPENDING_SCOPES = ("read:spending", "write:spending")
CONNECT_SCOPES = ("read:spending", "write:connections")


def _headers(
    sub: str = "auth0|alice",
    scopes: tuple[str, ...] = SPENDING_SCOPES,
) -> dict[str, str]:
    return auth_header(sub=sub, scopes=scopes)


def _connect(
    client: TestClient,
    *,
    sub: str = "auth0|alice",
    public_token: str = TEST_PUBLIC_TOKEN,
) -> dict:
    response = client.post(
        "/v1/plaid/exchange",
        json={"public_token": public_token},
        headers=_headers(sub, CONNECT_SCOPES),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _signed_webhook(
    client: TestClient,
    signer: WebhookSigner,
    gateway: FakePlaidGateway,
    payload: dict,
) -> object:
    gateway.webhook_key = signer.jwk
    body = json.dumps(payload).encode()
    token = signer.sign(body, iat=int(time.time()))
    return client.post(
        "/v1/webhooks/plaid",
        content=body,
        headers={"Plaid-Verification": token},
    )


def _snapshot_record(user_id: uuid.UUID) -> SpendingSnapshotRecord:
    return SpendingSnapshotRecord(
        id=uuid.uuid4(),
        user_id=user_id,
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
        category_key="dining",
        total_amount=Decimal("50.00"),
        currency="USD",
        computed_at=FIXED_NOW,
    )


def test_spending_routes_require_auth_and_scopes(
    spending_client: TestClient, user_store: InMemoryUserStore
) -> None:
    assert spending_client.get("/v1/spending/summary").status_code == 401
    assert spending_client.get("/v1/spending/recurring").status_code == 401
    assert spending_client.post("/v1/spending/refresh").status_code == 401

    forbidden_read = spending_client.get(
        "/v1/spending/summary",
        headers=_headers(scopes=("write:spending",)),
    )
    assert forbidden_read.status_code == 403
    assert forbidden_read.json()["error"]["code"] == "forbidden"
    assert forbidden_read.headers["Cache-Control"] == "no-store"
    assert forbidden_read.headers["Pragma"] == "no-cache"

    forbidden_recurring = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers(scopes=("write:spending",)),
    )
    assert forbidden_recurring.status_code == 403

    forbidden_refresh = spending_client.post(
        "/v1/spending/refresh",
        headers=_headers(scopes=("read:spending",)),
    )
    assert forbidden_refresh.status_code == 403
    assert forbidden_refresh.json()["error"]["code"] == "forbidden"
    assert user_store.create_count == 0

    allowed = spending_client.get(
        "/v1/spending/summary",
        headers=_headers(scopes=("read:spending",)),
    )
    assert allowed.status_code == 200
    assert user_store.create_count == 1


def test_exchange_marks_summary_stale_and_refresh_returns_fixture_totals(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    spending_store: InMemorySpendingStore,
    spending_cache,
    user_store: InMemoryUserStore,
) -> None:
    initial = spending_client.get(
        "/v1/spending/summary?months=3",
        headers=_headers(scopes=("read:spending",)),
    )
    assert initial.status_code == 200
    assert initial.json()["stale"] is False
    assert initial.json()["totals"]["spending"] == 0.0
    assert initial.headers["Cache-Control"] == "no-store"
    assert initial.headers["Pragma"] == "no-cache"

    _connect(spending_client)
    after_connect = spending_client.get(
        "/v1/spending/summary",
        headers=_headers(scopes=("read:spending",)),
    )
    assert after_connect.status_code == 200
    assert after_connect.json()["stale"] is True
    assert after_connect.json()["warnings"] == [WARNING_REFRESH_PENDING]
    alice_id = user_store.users["auth0|alice"].id
    assert spending_cache.is_summary_dirty(alice_id) is True

    plaid_gateway.sync_results[TEST_ACCESS_TOKEN] = TransactionSyncResult(
        transactions=tuple(_fixture_transactions())
    )
    response = spending_client.post("/v1/spending/refresh", headers=_headers())
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    body = response.json()
    assert set(body) == {
        "period",
        "currency",
        "totals",
        "categories",
        "monthly",
        "computed_at",
        "stale",
        "warnings",
    }
    assert body["period"] == {"start": "2026-09-01", "end": "2026-12-17", "months": 3}
    assert body["currency"] == "USD"
    assert body["totals"] == {
        "spending": 2018.24,
        "essentials": 1874.50,
        "flexible": 72.74,
    }
    assert body["monthly"][3] == {
        "month": "2026-12",
        "spending": 1860.75,
        "essentials": 1754.50,
        "flexible": 35.25,
    }
    assert [month["month"] for month in body["monthly"]] == [
        "2026-09",
        "2026-10",
        "2026-11",
        "2026-12",
    ]
    assert body["categories"][0] == {
        "key": "groceries",
        "label": "Groceries",
        "bucket": "essential",
        "monthly_average": 40.0,
        "protected": True,
    }
    assert all(
        set(category) == {"key", "label", "bucket", "monthly_average", "protected"}
        for category in body["categories"]
    )
    assert body["stale"] is False
    assert body["warnings"] == [WARNING_NON_USD]
    assert _parse_ts(body["computed_at"]) == FIXED_NOW

    summary = spending_client.get(
        "/v1/spending/summary?months=3",
        headers=_headers(scopes=("read:spending",)),
    )
    assert summary.status_code == 200
    assert summary.json()["totals"] == body["totals"]
    assert summary.json()["stale"] is False

    assert spending_store.rows
    assert all(row.user_id == alice_id for row in spending_store.rows)
    assert all(row.currency == "USD" for row in spending_store.rows)
    assert all(row.category_key != "" for row in spending_store.rows)
    for forbidden in (
        TEST_ACCESS_TOKEN,
        TEST_PLAID_ITEM_ID,
        "dedupe",
        "legacy1",
        "Secret Merchant",
    ):
        assert forbidden not in response.text
        assert forbidden not in summary.text


def test_summary_months_query_validation(spending_client: TestClient) -> None:
    for value in ("0", "13", "-1", "abc"):
        response = spending_client.get(
            f"/v1/spending/summary?months={value}",
            headers=_headers(scopes=("read:spending",)),
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Pragma"] == "no-cache"

    twelve = spending_client.get(
        "/v1/spending/summary?months=12",
        headers=_headers(scopes=("read:spending",)),
    )
    assert twelve.status_code == 200
    assert twelve.json()["period"]["months"] == 12
    assert len(twelve.json()["monthly"]) == 13


def test_cross_user_isolation_of_summaries_and_refresh(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    user_store: InMemoryUserStore,
    spending_store: InMemorySpendingStore,
) -> None:
    _connect(spending_client, sub="auth0|alice")
    plaid_gateway.sync_results[TEST_ACCESS_TOKEN] = TransactionSyncResult(
        transactions=tuple(_fixture_transactions())
    )
    alice_refresh = spending_client.post(
        "/v1/spending/refresh",
        headers=_headers("auth0|alice"),
    )
    assert alice_refresh.status_code == 200

    bob_summary = spending_client.get(
        "/v1/spending/summary",
        headers=_headers("auth0|bob", ("read:spending",)),
    )
    assert bob_summary.status_code == 200
    assert bob_summary.json()["totals"] == {
        "spending": 0.0,
        "essentials": 0.0,
        "flexible": 0.0,
    }
    assert bob_summary.json()["categories"] == []
    assert bob_summary.json()["warnings"] == []

    bob_recurring = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers("auth0|bob", ("read:spending",)),
    )
    assert bob_recurring.status_code == 200
    assert bob_recurring.json()["services"] == []
    assert bob_recurring.json()["buckets"] == []

    plaid_gateway.exchange_results["public-token-bob"] = ExchangeResult(
        access_token="access-sandbox-bob",
        plaid_item_id="item-sandbox-bob",
    )
    _connect(spending_client, sub="auth0|bob", public_token="public-token-bob")
    plaid_gateway.sync_results["access-sandbox-bob"] = TransactionSyncResult(
        transactions=(
            make_txn(
                "bob-1",
                amount="100.00",
                tx_date=date(2026, 12, 5),
                pfc_primary="FOOD_AND_DRINK",
                pfc_detailed="FOOD_AND_DRINK_GROCERIES",
            ),
        )
    )
    bob_refresh = spending_client.post(
        "/v1/spending/refresh",
        headers=_headers("auth0|bob"),
    )
    assert bob_refresh.status_code == 200
    assert bob_refresh.json()["totals"] == {
        "spending": 100.0,
        "essentials": 100.0,
        "flexible": 0.0,
    }

    alice_summary = spending_client.get(
        "/v1/spending/summary",
        headers=_headers("auth0|alice", ("read:spending",)),
    )
    assert alice_summary.json()["totals"] == {
        "spending": 2018.24,
        "essentials": 1874.50,
        "flexible": 72.74,
    }
    alice_id = user_store.users["auth0|alice"].id
    bob_id = user_store.users["auth0|bob"].id
    assert alice_id != bob_id
    assert any(row.user_id == alice_id for row in spending_store.rows)
    assert any(row.user_id == bob_id for row in spending_store.rows)
    assert all(row.category_key != "dining" or row.user_id != bob_id for row in spending_store.rows)


def test_refresh_rate_limit_returns_429_with_retry_after(spending_client: TestClient) -> None:
    for _ in range(10):
        response = spending_client.post("/v1/spending/refresh", headers=_headers())
        assert response.status_code == 200

    limited = spending_client.post("/v1/spending/refresh", headers=_headers())
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) > 0
    assert limited.headers["Cache-Control"] == "no-store"
    assert limited.headers["Pragma"] == "no-cache"


def test_recurring_merchant_names_are_transient_and_buckets_are_nameless(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    plaid_store: InMemoryPlaidStore,
    spending_store: InMemorySpendingStore,
) -> None:
    _connect(spending_client)
    plaid_gateway.recurring_results[TEST_ACCESS_TOKEN] = (
        RecurringStream(
            stream_id="stream-netflix",
            merchant="Netflix",
            amount=Decimal("15.49"),
            currency="USD",
            frequency="MONTHLY",
            is_active=True,
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_TV_AND_MOVIES",
            confidence="HIGH",
            last_charged=date(2026, 12, 2),
        ),
        RecurringStream(
            stream_id="stream-gym",
            merchant="Neighborhood Gym",
            amount=Decimal("40.00"),
            currency="USD",
            frequency="MONTHLY",
            is_active=True,
            pfc_primary="PERSONAL_CARE",
            pfc_detailed="PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS",
            confidence="HIGH",
            last_charged=date(2026, 12, 1),
        ),
        RecurringStream(
            stream_id="stream-xbox",
            merchant="Game Pass",
            amount=Decimal("10.00"),
            currency="USD",
            frequency="MONTHLY",
            is_active=True,
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_VIDEO_GAMES",
            confidence="HIGH",
            last_charged=date(2026, 12, 3),
        ),
    )

    response = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers(scopes=("read:spending",)),
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    body = response.json()
    assert set(body) == {"services", "buckets", "note"}
    assert body["note"] == RECURRING_NOTE
    assert [service["merchant"] for service in body["services"]] == [
        "Neighborhood Gym",
        "Netflix",
        "Game Pass",
    ]
    assert set(body["services"][0]) == {
        "id",
        "merchant",
        "monthly_amount",
        "frequency",
        "category_key",
        "last_charged",
        "review_eligible",
    }
    by_merchant = {service["merchant"]: service for service in body["services"]}
    assert by_merchant["Netflix"]["review_eligible"] is True
    assert by_merchant["Netflix"]["category_key"] == "streaming"
    assert by_merchant["Game Pass"]["review_eligible"] is True
    assert by_merchant["Neighborhood Gym"]["review_eligible"] is False
    assert all(service["id"].startswith("rec_") for service in body["services"])

    assert body["buckets"] == [
        {"service_type": "fitness", "count": 1, "monthly_total": 40.0},
        {"service_type": "gaming", "count": 1, "monthly_total": 10.0},
        {"service_type": "streaming", "count": 1, "monthly_total": 15.49},
    ]
    buckets_json = json.dumps(body["buckets"])
    for merchant in ("Netflix", "Neighborhood Gym", "Game Pass"):
        assert merchant not in buckets_json
    for forbidden in (TEST_ACCESS_TOKEN, TEST_PLAID_ITEM_ID, "stream-netflix"):
        assert forbidden not in response.text

    # Nothing persistent contains the merchant names or stream IDs.
    assert spending_store.rows == []
    persisted = repr(plaid_store.items)
    for merchant in ("Netflix", "Neighborhood Gym", "Game Pass"):
        assert merchant not in persisted
    assert "stream-netflix" not in persisted

    calls_before = plaid_gateway.call_names().count("get_recurring_transactions")
    second = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers(scopes=("read:spending",)),
    )
    assert second.status_code == 200
    assert second.json()["services"] == body["services"]
    assert plaid_gateway.call_names().count("get_recurring_transactions") == calls_before


def test_webhooks_invalidate_summary_and_recurring_caches(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    spending_cache,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _connect(spending_client)
    plaid_gateway.sync_results[TEST_ACCESS_TOKEN] = TransactionSyncResult(
        transactions=tuple(_fixture_transactions())
    )
    plaid_gateway.recurring_results[TEST_ACCESS_TOKEN] = (
        RecurringStream(
            stream_id="stream-1",
            merchant="Netflix",
            amount=Decimal("15.49"),
            currency="USD",
            frequency="MONTHLY",
            is_active=True,
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_TV_AND_MOVIES",
            confidence="HIGH",
            last_charged=date(2026, 12, 2),
        ),
    )
    assert spending_client.post("/v1/spending/refresh", headers=_headers()).status_code == 200
    recurring = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers(scopes=("read:spending",)),
    )
    assert recurring.status_code == 200
    assert spending_cache.snapshot_state()["summary_entries"] >= 1
    assert spending_cache.snapshot_state()["recurring_entries"] == 1
    recurring_calls = plaid_gateway.call_names().count("get_recurring_transactions")

    signer = WebhookSigner.generate()
    with caplog.at_level(logging.DEBUG):
        tx_response = _signed_webhook(
            spending_client,
            signer,
            plaid_gateway,
            {
                "webhook_type": "TRANSACTIONS",
                "webhook_code": "SYNC_UPDATES_AVAILABLE",
                "item_id": TEST_PLAID_ITEM_ID,
            },
        )
    assert tx_response.status_code == 200
    assert tx_response.json() == {"status": "processed"}
    assert spending_cache.snapshot_state()["summary_entries"] == 0
    assert spending_cache.snapshot_state()["recurring_entries"] == 1

    summary = spending_client.get(
        "/v1/spending/summary",
        headers=_headers(scopes=("read:spending",)),
    )
    assert summary.status_code == 200
    assert summary.json()["stale"] is True
    assert summary.json()["warnings"] == [WARNING_REFRESH_PENDING]
    assert summary.json()["totals"]["spending"] == 2018.24

    refreshed = spending_client.post("/v1/spending/refresh", headers=_headers())
    assert refreshed.status_code == 200
    assert refreshed.json()["stale"] is False
    assert refreshed.json()["warnings"] == [WARNING_NON_USD]
    assert spending_cache.snapshot_state()["summary_entries"] >= 1

    recurring_webhook = _signed_webhook(
        spending_client,
        signer,
        plaid_gateway,
        {
            "webhook_type": "RECURRING_TRANSACTIONS",
            "webhook_code": "RECURRING_TRANSACTIONS_UPDATE",
            "item_id": TEST_PLAID_ITEM_ID,
        },
    )
    assert recurring_webhook.status_code == 200
    assert spending_cache.snapshot_state()["recurring_entries"] == 0
    renewed = spending_client.get(
        "/v1/spending/recurring",
        headers=_headers(scopes=("read:spending",)),
    )
    assert renewed.status_code == 200
    assert renewed.json()["services"][0]["merchant"] == "Netflix"
    assert plaid_gateway.call_names().count("get_recurring_transactions") == recurring_calls + 1
    assert "Netflix" not in caplog.text
    assert TEST_ACCESS_TOKEN not in caplog.text


def test_partial_failure_api_returns_safe_warnings_and_never_logs_raw_data(
    spending_client: TestClient,
    plaid_gateway: FakePlaidGateway,
    spending_store: InMemorySpendingStore,
    spending_cache,
    user_store: InMemoryUserStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _connect(spending_client)
    plaid_gateway.exchange_results["public-token-b"] = ExchangeResult(
        access_token="access-sandbox-fail-secret",
        plaid_item_id="item-sandbox-fail-secret",
    )
    _connect(spending_client, public_token="public-token-b")
    secret_merchant = "Very Secret Merchant Name"
    secret_txn_id = "secret-transaction-id-123"
    plaid_gateway.sync_results[TEST_ACCESS_TOKEN] = TransactionSyncResult(
        transactions=(
            make_txn(
                secret_txn_id,
                amount="25.50",
                tx_date=date(2026, 12, 5),
                pfc_primary="FOOD_AND_DRINK",
                pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
            ),
        )
    )
    plaid_gateway.item_errors[("sync_transactions", "access-sandbox-fail-secret")] = (
        PlaidGatewayError("connection_error")
    )
    plaid_gateway.recurring_results[TEST_ACCESS_TOKEN] = (
        RecurringStream(
            stream_id="secret-stream-id",
            merchant=secret_merchant,
            amount=Decimal("15.49"),
            currency="USD",
            frequency="MONTHLY",
            is_active=True,
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_TV_AND_MOVIES",
            confidence="HIGH",
            last_charged=date(2026, 12, 2),
        ),
    )

    with caplog.at_level(logging.DEBUG):
        refresh = spending_client.post("/v1/spending/refresh", headers=_headers())
        recurring = spending_client.get(
            "/v1/spending/recurring",
            headers=_headers(scopes=("read:spending",)),
        )

    assert refresh.status_code == 200
    body = refresh.json()
    assert body["stale"] is True
    assert body["warnings"] == [WARNING_PARTIAL_FAILURE]
    assert body["totals"]["flexible"] == 25.50
    assert refresh.headers["Cache-Control"] == "no-store"
    for forbidden in (
        TEST_ACCESS_TOKEN,
        "access-sandbox-fail-secret",
        "item-sandbox-fail-secret",
        secret_txn_id,
        secret_merchant,
        "connection_error",
        "plaid-request",
    ):
        assert forbidden not in refresh.text
    for forbidden in (
        TEST_ACCESS_TOKEN,
        "access-sandbox-fail-secret",
        "item-sandbox-fail-secret",
        secret_txn_id,
        secret_merchant,
        "plaid-request",
    ):
        assert forbidden not in caplog.text
    assert "connection_error" in caplog.text

    alice_id = user_store.users["auth0|alice"].id
    assert spending_cache.is_summary_dirty(alice_id) is True

    assert recurring.status_code == 200
    assert [s["merchant"] for s in recurring.json()["services"]] == [secret_merchant]
    assert secret_merchant not in json.dumps(recurring.json()["buckets"])
    assert secret_merchant not in caplog.text
    assert "secret-stream-id" not in recurring.text
    persisted = repr(spending_store.rows)
    assert secret_merchant not in persisted
    assert secret_txn_id not in persisted
    assert "access-sandbox" not in caplog.text


def test_unconfigured_plaid_refresh_returns_503_and_preserves_saved_summary(
    spending_client: TestClient,
    plaid_app: FastAPI,
    plaid_store: InMemoryPlaidStore,
    spending_store: InMemorySpendingStore,
    token_cipher: TokenCipher,
    user_store: InMemoryUserStore,
) -> None:
    me = spending_client.get("/v1/me", headers=_headers(scopes=("read:spending",)))
    assert me.status_code == 200
    user = user_store.users["auth0|alice"]
    token = token_cipher.encrypt(
        "access-sandbox-unconfigured",
        aad=token_aad(user.id, "item-sandbox-unconfigured"),
    )
    asyncio.run(
        plaid_store.create(
            NewPlaidItem(
                user_id=user.id,
                plaid_item_id="item-sandbox-unconfigured",
                institution_id="ins_109508",
                token=token,
            )
        )
    )
    spending_store.rows.append(_snapshot_record(user.id))
    plaid_app.dependency_overrides[get_plaid_gateway] = lambda: UnavailablePlaidGateway()

    refresh = spending_client.post("/v1/spending/refresh", headers=_headers())
    assert refresh.status_code == 503
    assert refresh.json()["error"]["code"] == "service_unavailable"
    assert refresh.headers["Cache-Control"] == "no-store"
    assert refresh.headers["Pragma"] == "no-cache"
    assert "access-sandbox-unconfigured" not in refresh.text

    summary = spending_client.get(
        "/v1/spending/summary",
        headers=_headers(scopes=("read:spending",)),
    )
    assert summary.status_code == 200
    assert summary.json()["totals"]["flexible"] == 50.0

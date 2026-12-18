import asyncio
import calendar
import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.core.crypto import TokenCipher, token_aad
from app.core.errors import AppError
from app.schemas.spending import (
    SpendingPeriod,
    SpendingSummaryResponse,
    SpendingTotals,
)
from app.services.plaid_sdk import (
    PlaidGatewayError,
    RecurringStream,
    TransactionSyncResult,
    UnavailablePlaidGateway,
)
from app.services.plaid_store import NewPlaidItem, PlaidItemRecord
from app.services.spending_cache import SpendingCache
from app.services.spending_service import (
    RECURRING_NOTE,
    WARNING_NON_USD,
    WARNING_PAGE_LIMIT,
    WARNING_PARTIAL_FAILURE,
    WARNING_REFRESH_PENDING,
    WARNING_TIMEOUT,
    SpendingService,
)
from app.services.spending_store import SpendingSnapshotRecord
from app.services.users import LocalUser

from tests.plaid_helpers import (
    TEST_ACCESS_TOKEN,
    TEST_PLAID_ITEM_ID,
    TEST_TOKEN_KEY,
    FakePlaidGateway,
    InMemoryPlaidStore,
)
from tests.spending_helpers import (
    FIXED_NOW,
    InMemorySpendingStore,
    make_txn,
)
from tests.test_spending_aggregation import _fixture_transactions

TODAY = date(2026, 12, 17)


class MutableClock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds

    def now(self) -> datetime:
        return FIXED_NOW + timedelta(seconds=self.seconds)


def _user(sub: str = "auth0|spending-user") -> LocalUser:
    return LocalUser(id=uuid.uuid4(), auth0_sub=sub, created_at=FIXED_NOW)


def _cipher() -> TokenCipher:
    return TokenCipher.from_base64(TEST_TOKEN_KEY, key_version=1)


async def _seed_item(
    plaid_store: InMemoryPlaidStore,
    cipher: TokenCipher,
    user: LocalUser,
    *,
    plaid_item_id: str = "item-sandbox-1",
    access_token: str = "access-sandbox-1",  # noqa: S107
) -> PlaidItemRecord:
    token = cipher.encrypt(access_token, aad=token_aad(user.id, plaid_item_id))
    return await plaid_store.create(
        NewPlaidItem(
            user_id=user.id,
            plaid_item_id=plaid_item_id,
            institution_id="ins_109508",
            token=token,
        )
    )


def _add_snapshot(
    store: InMemorySpendingStore,
    user_id: uuid.UUID,
    period_start: date,
    category_key: str,
    total: str,
    *,
    computed_at: datetime | None = None,
) -> None:
    last_day = calendar.monthrange(period_start.year, period_start.month)[1]
    store.rows.append(
        SpendingSnapshotRecord(
            id=uuid.uuid4(),
            user_id=user_id,
            period_start=period_start,
            period_end=date(period_start.year, period_start.month, last_day),
            category_key=category_key,
            total_amount=Decimal(total),
            currency="USD",
            computed_at=computed_at or FIXED_NOW,
        )
    )


def _service(
    *,
    spending_store: InMemorySpendingStore | None = None,
    plaid_store: InMemoryPlaidStore | None = None,
    gateway: FakePlaidGateway | None = None,
    cipher: TokenCipher | None = None,
    cache: SpendingCache | None = None,
    now: Any = None,
    **kwargs: Any,
) -> SpendingService:
    return SpendingService(
        spending_store=spending_store or InMemorySpendingStore(),
        plaid_store=plaid_store or InMemoryPlaidStore(),
        gateway=gateway or FakePlaidGateway(),
        cipher=cipher or _cipher(),
        cache=cache or SpendingCache(),
        now=now or (lambda: FIXED_NOW),
        **kwargs,
    )


def _stream(
    stream_id: str,
    merchant: str,
    amount: str,
    frequency: str,
    *,
    primary: str = "ENTERTAINMENT",
    detailed: str = "ENTERTAINMENT_TV_AND_MOVIES",
    confidence: str | None = "HIGH",
    currency: str | None = "USD",
    is_active: bool = True,
    last_charged: date | None = date(2026, 12, 2),
) -> RecurringStream:
    return RecurringStream(
        stream_id=stream_id,
        merchant=merchant,
        amount=Decimal(amount),
        currency=currency,
        frequency=frequency,
        is_active=is_active,
        pfc_primary=primary,
        pfc_detailed=detailed,
        confidence=confidence,
        last_charged=last_charged,
    )


# Refresh and persistence --------------------------------------------------


async def test_refresh_persists_snapshots_and_summary_matches_fixture(
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=tuple(_fixture_transactions())
    )
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
    )

    with caplog.at_level(logging.DEBUG):
        response = await service.refresh(user)

    assert response.period.start == date(2026, 9, 1)
    assert response.period.end == date(2026, 12, 17)
    assert response.period.months == 3
    assert response.currency == "USD"
    assert response.totals.spending == 2018.24
    assert response.totals.essentials == 1874.50
    assert response.totals.flexible == 72.74
    assert response.stale is False
    assert response.warnings == [WARNING_NON_USD]
    assert response.computed_at == FIXED_NOW

    assert [month.month for month in response.monthly] == [
        "2026-09",
        "2026-10",
        "2026-11",
        "2026-12",
    ]
    assert response.monthly[0].model_dump() == {
        "month": "2026-09",
        "spending": 0.0,
        "essentials": 0.0,
        "flexible": 0.0,
    }
    assert response.monthly[1].model_dump() == {
        "month": "2026-10",
        "spending": 12.0,
        "essentials": 0.0,
        "flexible": 12.0,
    }
    assert response.monthly[2].model_dump() == {
        "month": "2026-11",
        "spending": 145.49,
        "essentials": 120.0,
        "flexible": 25.49,
    }
    assert response.monthly[3].model_dump() == {
        "month": "2026-12",
        "spending": 1860.75,
        "essentials": 1754.50,
        "flexible": 35.25,
    }
    assert [(c.key, c.monthly_average, c.bucket, c.protected) for c in response.categories] == [
        ("groceries", 40.0, "essential", True),
        ("streaming", 5.16, "flexible", False),
        ("gaming", 4.0, "flexible", False),
        ("dining", 3.33, "flexible", False),
        ("alcohol", 0.0, "other", True),
        ("coffee", 0.0, "flexible", False),
        ("food_other", 0.0, "essential", True),
        ("loan_payments", 0.0, "essential", True),
        ("other_other", 0.0, "other", True),
        ("rent", 0.0, "essential", True),
    ]

    persisted = {
        (row.period_start, row.category_key): row.total_amount for row in spending_store.rows
    }
    assert persisted[(date(2026, 6, 1), "groceries")] == Decimal("7.00")
    assert persisted[(date(2026, 10, 1), "gaming")] == Decimal("12.00")
    assert persisted[(date(2026, 11, 1), "dining")] == Decimal("10.00")
    assert persisted[(date(2026, 12, 1), "dining")] == Decimal("29.00")
    assert persisted[(date(2026, 12, 1), "gifts")] == Decimal("0.00")
    assert all(row.computed_at == FIXED_NOW for row in spending_store.rows)
    assert all(row.currency == "USD" for row in spending_store.rows)
    assert spending_store.replace_calls == 1

    summary_json = response.model_dump_json()
    for raw_text in (
        "Secret Merchant",
        "txn",
        TEST_ACCESS_TOKEN,
        TEST_PLAID_ITEM_ID,
        "dedupe",
        "legacy1",
    ):
        assert raw_text not in summary_json
    assert "Secret Merchant" not in caplog.text
    assert TEST_ACCESS_TOKEN not in caplog.text

    # Cached summary is returned without another sync.
    gateway_calls = len(gateway.calls)
    cached = await service.get_summary(user, months=3)
    assert cached.totals == response.totals
    assert len(gateway.calls) == gateway_calls
    assert spending_store.replace_calls == 1


async def test_summary_uses_full_months_for_average_and_separates_mtd() -> None:
    user = _user()
    spending_store = InMemorySpendingStore()
    computed = FIXED_NOW - timedelta(hours=2)
    _add_snapshot(
        spending_store, user.id, date(2026, 9, 1), "dining", "30.00", computed_at=computed
    )
    _add_snapshot(
        spending_store, user.id, date(2026, 10, 1), "dining", "60.00", computed_at=computed
    )
    _add_snapshot(
        spending_store,
        user.id,
        date(2026, 11, 1),
        "dining",
        "90.00",
        computed_at=FIXED_NOW - timedelta(hours=1),
    )
    _add_snapshot(
        spending_store, user.id, date(2026, 11, 1), "rent", "1000.00", computed_at=computed
    )
    _add_snapshot(
        spending_store, user.id, date(2026, 12, 1), "dining", "200.00", computed_at=computed
    )
    _add_snapshot(
        spending_store, user.id, date(2026, 12, 1), "coffee", "10.00", computed_at=computed
    )
    service = _service(spending_store=spending_store)

    response = await service.get_summary(user, months=3)

    assert response.period.start == date(2026, 9, 1)
    assert response.period.end == date(2026, 12, 17)
    assert response.totals.spending == 1390.00
    assert response.totals.essentials == 1000.00
    assert response.totals.flexible == 390.00
    assert response.stale is False
    assert response.warnings == []
    assert response.computed_at == FIXED_NOW - timedelta(hours=1)
    assert [month.model_dump() for month in response.monthly] == [
        {"month": "2026-09", "spending": 30.0, "essentials": 0.0, "flexible": 30.0},
        {"month": "2026-10", "spending": 60.0, "essentials": 0.0, "flexible": 60.0},
        {"month": "2026-11", "spending": 1090.0, "essentials": 1000.0, "flexible": 90.0},
        {"month": "2026-12", "spending": 210.0, "essentials": 0.0, "flexible": 210.0},
    ]
    assert [(c.key, c.monthly_average, c.protected) for c in response.categories] == [
        ("rent", 333.33, True),
        ("dining", 60.0, False),
        ("coffee", 0.0, False),
    ]

    one_month = await service.get_summary(user, months=1)
    assert one_month.period.start == date(2026, 11, 1)
    assert one_month.totals.spending == 1300.00
    assert one_month.totals.essentials == 1000.00
    assert one_month.totals.flexible == 300.00
    assert [c.key for c in one_month.categories] == ["rent", "dining", "coffee"]
    assert one_month.categories[1].monthly_average == 90.0


async def test_summary_months_must_be_between_one_and_twelve() -> None:
    user = _user()
    service = _service()

    for months in (0, 13, -1):
        with pytest.raises(AppError) as exc_info:
            await service.get_summary(user, months=months)
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "validation_error"


async def test_summary_cache_expires_after_six_hours_and_invalidates() -> None:
    user = _user()
    clock = MutableClock()
    cache = SpendingCache(clock=clock)
    spending_store = InMemorySpendingStore()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    cipher = _cipher()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "10.00")
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        now=clock.now,
    )

    first = await service.get_summary(user, months=3)
    assert first.totals.flexible == 10.00
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "coffee", "5.00")

    clock.seconds = 6 * 60 * 60 - 1
    cached = await service.get_summary(user, months=3)
    assert cached.totals.flexible == 10.00

    clock.seconds = 6 * 60 * 60
    refreshed = await service.get_summary(user, months=3)
    assert refreshed.totals.flexible == 15.00

    cache.invalidate_summary(user.id)
    stale = await service.get_summary(user, months=3)
    assert stale.stale is True
    assert stale.warnings == [WARNING_REFRESH_PENDING]
    assert cache.is_summary_dirty(user.id) is True

    # A successful refresh clears dirty state.
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=(make_txn("fresh", amount="40.00", tx_date=date(2026, 12, 10)),)
    )
    refreshed_response = await service.refresh(user)
    assert refreshed_response.stale is False
    assert refreshed_response.totals.spending == 40.00
    assert cache.is_summary_dirty(user.id) is False


async def test_refresh_calls_plaid_refresh_at_most_once_per_hour_per_item() -> None:
    user = _user()
    clock = MutableClock()
    cache = SpendingCache(clock=clock)
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    cipher = _cipher()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=(make_txn("t1", amount="10.00"),)
    )
    service = _service(
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        now=clock.now,
    )

    await service.refresh(user)
    assert gateway.call_names() == ["refresh_transactions", "sync_transactions"]

    clock.seconds = 1800
    await service.refresh(user)
    assert gateway.call_names() == [
        "refresh_transactions",
        "sync_transactions",
        "sync_transactions",
    ]

    clock.seconds = 3599
    await service.refresh(user)
    assert gateway.call_names().count("refresh_transactions") == 1
    assert gateway.call_names().count("sync_transactions") == 3

    clock.seconds = 3600
    await service.refresh(user)
    assert gateway.call_names().count("refresh_transactions") == 2
    assert gateway.call_names().count("sync_transactions") == 4


async def test_refresh_rate_limit_is_ten_per_hour() -> None:
    user = _user()
    clock = MutableClock()
    cache = SpendingCache(clock=clock)
    service = _service(cache=cache, now=clock.now, rate_limit_enabled=True)

    for _ in range(10):
        response = await service.refresh(user)
        assert response.totals.spending == 0.0

    with pytest.raises(AppError) as exc_info:
        await service.refresh(user)
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "rate_limited"
    assert exc_info.value.headers == {"Retry-After": "3600"}

    clock.seconds = 3600
    allowed = await service.refresh(user)
    assert allowed.totals.spending == 0.0


async def test_refresh_with_no_items_clears_snapshots_and_cache() -> None:
    user = _user()
    spending_store = InMemorySpendingStore()
    cache = SpendingCache()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "10.00")
    cache.set_summary(user.id, 3, _empty_summary(), ttl_seconds=60)
    cache.invalidate_recurring(user.id)
    cache.mark_summary_dirty(user.id)
    service = _service(spending_store=spending_store, cache=cache)

    response = await service.refresh(user)

    assert spending_store.rows == []
    assert response.totals.spending == 0.0
    assert response.categories == []
    assert response.stale is False
    assert response.warnings == []
    assert cache.is_summary_dirty(user.id) is False


def _empty_summary() -> SpendingSummaryResponse:
    return SpendingSummaryResponse(
        period=SpendingPeriod(start=date(2026, 9, 1), end=TODAY, months=3),
        currency="USD",
        totals=SpendingTotals(spending=0.0, essentials=0.0, flexible=0.0),
        categories=[],
        monthly=[],
        computed_at=FIXED_NOW,
        stale=False,
        warnings=[],
    )


async def test_timed_out_refresh_falls_back_to_stored_snapshots_as_stale() -> None:
    user = _user()
    spending_store = InMemorySpendingStore()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    cipher = _cipher()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "50.00")
    await _seed_item(plaid_store, cipher, user, access_token="access-a")

    async def slow_sync(access_token: str) -> TransactionSyncResult:
        del access_token
        await asyncio.sleep(0.2)
        return TransactionSyncResult(transactions=(make_txn("late", amount="99.00"),))

    gateway.sync_transactions = slow_sync  # type: ignore[method-assign]
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        timeout_seconds=0.01,
    )

    response = await service.refresh(user)

    assert response.stale is True
    assert response.warnings == [WARNING_TIMEOUT]
    assert response.totals.flexible == 50.00
    assert len(spending_store.rows) == 1
    assert spending_store.rows[0].total_amount == Decimal("50.00")


# Partial failures and safe logging ---------------------------------------


async def test_partial_item_failure_uses_remaining_items_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, plaid_item_id="item-a", access_token="access-a")
    await _seed_item(plaid_store, cipher, user, plaid_item_id="item-b", access_token="access-b")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=(make_txn("a1", amount="10.00"),)
    )
    gateway.sync_results["access-b"] = TransactionSyncResult(
        transactions=(
            make_txn(
                "b1",
                amount="20.00",
                pfc_primary="FOOD_AND_DRINK",
                pfc_detailed="FOOD_AND_DRINK_GROCERIES",
            ),
        )
    )
    gateway.item_errors[("sync_transactions", "access-b")] = PlaidGatewayError("connection_error")
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
    )

    with caplog.at_level(logging.DEBUG):
        first = await service.refresh(user)

    assert first.stale is True
    assert first.warnings == [WARNING_PARTIAL_FAILURE]
    assert first.totals.flexible == 10.00
    assert first.totals.essentials == 0.0
    assert first.totals.spending == 10.00
    rows = {row.category_key: row.total_amount for row in spending_store.rows}
    assert rows == {"dining": Decimal("10.00")}
    assert "access-b" not in caplog.text
    assert TEST_ACCESS_TOKEN not in caplog.text
    assert str(user.id) not in caplog.text
    synced = {record.plaid_item_id: record.last_synced_at for record in plaid_store.items.values()}
    assert synced["item-a"] is not None
    assert synced["item-b"] is None

    del gateway.item_errors[("sync_transactions", "access-b")]
    second = await service.refresh(user)
    assert second.stale is False
    assert second.warnings == []
    assert second.totals.spending == 30.00
    assert second.totals.essentials == 20.00
    assert second.totals.flexible == 10.00
    rows = {row.category_key: row.total_amount for row in spending_store.rows}
    assert rows == {"dining": Decimal("10.00"), "groceries": Decimal("20.00")}


async def test_truncated_sync_marks_response_stale_with_warning() -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=(make_txn("t1", amount="10.00"),),
        truncated=True,
    )
    service = _service(
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
    )

    response = await service.refresh(user)

    assert response.stale is True
    assert response.warnings == [WARNING_PAGE_LIMIT]
    assert response.totals.flexible == 10.00


async def test_undecryptable_token_is_partial_failure_without_leaking(
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    wrong_token = cipher.encrypt(
        "access-secret-value",
        aad=token_aad(uuid.uuid4(), "wrong-item"),
    )
    await plaid_store.create(
        NewPlaidItem(
            user_id=user.id,
            plaid_item_id="item-bad",
            institution_id="ins_109508",
            token=wrong_token,
        )
    )
    service = _service(plaid_store=plaid_store, cipher=cipher)

    with caplog.at_level(logging.DEBUG):
        response = await service.refresh(user)

    assert response.stale is True
    assert response.warnings == [WARNING_PARTIAL_FAILURE]
    assert response.totals.spending == 0.0
    assert "access-secret-value" not in caplog.text
    assert wrong_token.ciphertext.hex() not in caplog.text


async def test_unconfigured_plaid_returns_503_and_keeps_snapshots() -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "50.00")
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=UnavailablePlaidGateway(),  # type: ignore[arg-type]
        cipher=cipher,
    )

    with pytest.raises(AppError) as exc_info:
        await service.refresh(user)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "service_unavailable"
    assert len(spending_store.rows) == 1
    summary = await service.get_summary(user, months=3)
    assert summary.totals.flexible == 50.00


async def test_handle_connect_invalidates_cache_and_marks_stale() -> None:
    user = _user()
    cache = SpendingCache()
    service = _service(cache=cache)
    first = await service.get_summary(user, months=3)
    assert first.stale is False
    assert cache.snapshot_state()["summary_entries"] == 1

    service.handle_connect(user)

    assert cache.snapshot_state()["summary_entries"] == 0
    assert cache.is_summary_dirty(user.id) is True
    stale = await service.get_summary(user, months=3)
    assert stale.stale is True
    assert stale.warnings == [WARNING_REFRESH_PENDING]


# Recurring ----------------------------------------------------------------


async def test_recurring_normalizes_frequencies_filters_and_hides_names_in_buckets() -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    services = (
        _stream(
            "s1",
            "Netflix",
            "3.50",
            "WEEKLY",
        ),
        _stream(
            "s2",
            "Spotify",
            "5.00",
            "BIWEEKLY",
            primary="ENTERTAINMENT",
            detailed="ENTERTAINMENT_MUSIC_AND_AUDIO",
        ),
        _stream(
            "s3",
            "GymCo",
            "40.00",
            "MONTHLY",
            primary="PERSONAL_CARE",
            detailed="PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS",
        ),
        _stream(
            "s4",
            "Xbox",
            "10.00",
            "SEMI_MONTHLY",
            primary="ENTERTAINMENT",
            detailed="ENTERTAINMENT_VIDEO_GAMES",
        ),
        _stream(
            "s5",
            "InsureCo",
            "1200.00",
            "ANNUALLY",
            primary="GENERAL_SERVICES",
            detailed="GENERAL_SERVICES_INSURANCE",
        ),
        _stream("s1", "Duplicate", "99.00", "MONTHLY"),
        _stream("inactive", "InactiveCo", "20.00", "MONTHLY", is_active=False),
        _stream("foreign", "ForeignCo", "20.00", "MONTHLY", currency="EUR"),
        _stream("unknown", "UnknownFreqCo", "20.00", "UNKNOWN"),
        _stream("low-conf", "LowConfCo", "15.00", "MONTHLY", confidence="LOW"),
    )
    gateway.recurring_results["access-a"] = services
    service = _service(plaid_store=plaid_store, gateway=gateway, cipher=cipher)

    response = await service.get_recurring(user)

    assert response.note == RECURRING_NOTE
    assert [s.merchant for s in response.services] == [
        "InsureCo",
        "GymCo",
        "Xbox",
        "Netflix",
        "LowConfCo",
        "Spotify",
    ]
    by_merchant = {s.merchant: s for s in response.services}
    assert by_merchant["Netflix"].monthly_amount == 15.16
    assert by_merchant["Netflix"].frequency == "WEEKLY"
    assert by_merchant["Netflix"].category_key == "streaming"
    assert by_merchant["Netflix"].review_eligible is True
    assert by_merchant["Netflix"].last_charged == date(2026, 12, 2)
    assert by_merchant["Netflix"].id == (
        "rec_" + hashlib.sha256(f"{user.id}:s1".encode()).hexdigest()[:16]
    )
    assert by_merchant["Spotify"].monthly_amount == 10.85
    assert by_merchant["Spotify"].frequency == "BIWEEKLY"
    assert by_merchant["Spotify"].review_eligible is True
    assert by_merchant["GymCo"].monthly_amount == 40.00
    assert by_merchant["GymCo"].category_key == "fitness"
    assert by_merchant["GymCo"].review_eligible is False
    assert by_merchant["Xbox"].monthly_amount == 20.00
    assert by_merchant["Xbox"].category_key == "gaming"
    assert by_merchant["Xbox"].review_eligible is True
    assert by_merchant["InsureCo"].monthly_amount == 100.00
    assert by_merchant["InsureCo"].frequency == "ANNUALLY"
    assert by_merchant["InsureCo"].category_key == "insurance"
    assert by_merchant["InsureCo"].review_eligible is False
    assert by_merchant["LowConfCo"].category_key == "other_other"
    assert by_merchant["LowConfCo"].review_eligible is False

    assert [b.model_dump() for b in response.buckets] == [
        {"service_type": "fitness", "count": 1, "monthly_total": 40.0},
        {"service_type": "gaming", "count": 1, "monthly_total": 20.0},
        {"service_type": "insurance", "count": 1, "monthly_total": 100.0},
        {"service_type": "other_other", "count": 1, "monthly_total": 15.0},
        {"service_type": "streaming", "count": 2, "monthly_total": 26.01},
    ]
    buckets_json = json.dumps([b.model_dump() for b in response.buckets])
    for merchant in by_merchant:
        assert merchant not in buckets_json


async def test_recurring_cache_respects_five_minute_ttl_and_invalidation() -> None:
    user = _user()
    clock = MutableClock()
    cache = SpendingCache(clock=clock)
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    gateway.recurring_results["access-a"] = (_stream("s1", "Netflix", "15.49", "MONTHLY"),)
    service = _service(
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        now=clock.now,
    )

    first = await service.get_recurring(user)
    assert len(first.services) == 1
    assert gateway.call_names().count("get_recurring_transactions") == 1

    clock.seconds = 299
    second = await service.get_recurring(user)
    assert second.services[0].merchant == "Netflix"
    assert gateway.call_names().count("get_recurring_transactions") == 1

    clock.seconds = 301
    await service.get_recurring(user)
    assert gateway.call_names().count("get_recurring_transactions") == 2

    cache.invalidate_recurring(user.id)
    await service.get_recurring(user)
    assert gateway.call_names().count("get_recurring_transactions") == 3


async def test_recurring_partial_failure_is_not_cached_and_logs_no_names(
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, plaid_item_id="item-a", access_token="access-a")
    await _seed_item(plaid_store, cipher, user, plaid_item_id="item-b", access_token="access-b")
    gateway.recurring_results["access-a"] = (
        _stream("s1", "Secret Streaming Merchant", "15.49", "MONTHLY"),
    )
    gateway.item_errors[("get_recurring_transactions", "access-b")] = PlaidGatewayError(
        "connection_error"
    )
    cache = SpendingCache()
    service = _service(
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
    )

    with caplog.at_level(logging.DEBUG):
        first = await service.get_recurring(user)
        second = await service.get_recurring(user)

    assert [s.merchant for s in first.services] == ["Secret Streaming Merchant"]
    assert first.buckets[0].service_type == "streaming"
    assert [s.merchant for s in second.services] == ["Secret Streaming Merchant"]
    assert gateway.call_names().count("get_recurring_transactions") == 4
    assert cache.snapshot_state()["recurring_entries"] == 0
    assert "Secret Streaming Merchant" not in caplog.text
    assert "access-b" not in caplog.text


async def test_recurring_without_items_returns_empty_with_note() -> None:
    user = _user()
    service = _service()

    response = await service.get_recurring(user)

    assert response.model_dump() == {
        "services": [],
        "buckets": [],
        "note": RECURRING_NOTE,
    }


async def test_recurring_timeout_returns_empty_without_caching() -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    gateway = FakePlaidGateway()
    await _seed_item(plaid_store, cipher, user, access_token="access-a")

    async def slow_recurring(access_token: str) -> tuple[RecurringStream, ...]:
        del access_token
        await asyncio.sleep(0.2)
        return (_stream("s1", "LateCo", "10.00", "MONTHLY"),)

    gateway.get_recurring_transactions = slow_recurring  # type: ignore[method-assign]
    cache = SpendingCache()
    service = _service(
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        timeout_seconds=0.01,
    )

    response = await service.get_recurring(user)

    assert response.services == []
    assert response.buckets == []
    assert response.note == RECURRING_NOTE
    assert cache.snapshot_state()["recurring_entries"] == 0


# Disconnect ---------------------------------------------------------------


async def test_disconnect_recomputes_from_remaining_items_then_deletes() -> None:
    user = _user()
    cache = SpendingCache()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    gateway = FakePlaidGateway()
    item_a = await _seed_item(
        plaid_store, cipher, user, plaid_item_id="item-a", access_token="access-a"
    )
    await _seed_item(plaid_store, cipher, user, plaid_item_id="item-b", access_token="access-b")
    gateway.sync_results["access-a"] = TransactionSyncResult(
        transactions=(make_txn("a1", amount="10.00"),)
    )
    gateway.sync_results["access-b"] = TransactionSyncResult(
        transactions=(
            make_txn(
                "b1",
                amount="20.00",
                pfc_primary="FOOD_AND_DRINK",
                pfc_detailed="FOOD_AND_DRINK_GROCERIES",
            ),
        )
    )
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
    )
    initial = await service.refresh(user)
    assert initial.totals.spending == 30.00

    await plaid_store.delete_owned(item_a.id, user.id)
    await service.handle_disconnect(user, item_id=item_a.id)

    recomputed = await service.get_summary(user, months=3)
    assert recomputed.stale is False
    assert recomputed.totals.spending == 20.00
    assert recomputed.totals.essentials == 20.00
    assert recomputed.totals.flexible == 0.0
    rows = {row.category_key: row.total_amount for row in spending_store.rows}
    assert rows == {"groceries": Decimal("20.00")}

    remaining = await plaid_store.list_for_user(user.id)
    await plaid_store.delete_owned(remaining[0].id, user.id)
    await service.handle_disconnect(user, item_id=remaining[0].id)

    assert spending_store.rows == []
    assert cache.is_summary_dirty(user.id) is False
    assert cache.snapshot_state()["summary_entries"] == 0
    assert cache.snapshot_state()["recurring_entries"] == 0
    final = await service.get_summary(user, months=3)
    assert final.totals.spending == 0.0
    assert final.categories == []
    assert final.stale is False
    assert final.warnings == []


async def test_disconnect_recompute_timeout_deletes_possibly_stale_snapshots() -> None:
    user = _user()
    cache = SpendingCache()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    gateway = FakePlaidGateway()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "50.00")
    await _seed_item(plaid_store, cipher, user, access_token="access-a")

    async def slow_sync(access_token: str) -> TransactionSyncResult:
        del access_token
        await asyncio.sleep(0.2)
        return TransactionSyncResult(transactions=(make_txn("late", amount="10.00"),))

    gateway.sync_transactions = slow_sync  # type: ignore[method-assign]
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        timeout_seconds=0.01,
    )

    await service.handle_disconnect(user)

    assert spending_store.rows == []
    assert cache.is_summary_dirty(user.id) is True
    assert cache.snapshot_state()["summary_entries"] == 0


async def test_disconnect_recompute_unavailable_deletes_snapshots() -> None:
    user = _user()
    cipher = _cipher()
    plaid_store = InMemoryPlaidStore()
    spending_store = InMemorySpendingStore()
    _add_snapshot(spending_store, user.id, date(2026, 12, 1), "dining", "50.00")
    await _seed_item(plaid_store, cipher, user, access_token="access-a")
    cache = SpendingCache()
    service = _service(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=UnavailablePlaidGateway(),  # type: ignore[arg-type]
        cipher=cipher,
        cache=cache,
    )

    await service.handle_disconnect(user)

    assert spending_store.rows == []
    assert cache.is_summary_dirty(user.id) is True

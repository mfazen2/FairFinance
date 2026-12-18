"""Spending aggregation, recurring services, and cache orchestration.

Raw transaction projections are held in memory only for the duration of a
refresh. Only category-level monthly totals are persisted; recurring merchant
names are returned transiently to the owner and cached in memory briefly.
"""

import asyncio
import calendar
import hashlib
import logging
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.crypto import TokenCipher, TokenDecryptionError, token_aad
from app.core.errors import AppError
from app.db.session import get_session
from app.schemas.spending import (
    CategorySummary,
    MonthlySpending,
    RecurringBucket,
    RecurringResponse,
    RecurringService,
    SpendingPeriod,
    SpendingSummaryResponse,
    SpendingTotals,
)
from app.services.categorization import (
    CategoryBucket,
    categorize_fields,
    category_spec,
    is_excluded_transaction,
)
from app.services.plaid_deps import (
    get_plaid_gateway,
    get_plaid_store,
    get_token_cipher,
    not_configured_error,
)
from app.services.plaid_sdk import (
    PlaidGateway,
    PlaidGatewayError,
    PlaidNotConfiguredError,
    RecurringStream,
    SpendTxn,
)
from app.services.plaid_store import PlaidItemRecord, PlaidStore
from app.services.spending_cache import SpendingCache
from app.services.spending_store import (
    NewSpendingSnapshotRow,
    SpendingSnapshotRecord,
    SpendingStore,
    SqlAlchemySpendingStore,
)
from app.services.users import LocalUser

logger = logging.getLogger(__name__)

DEFAULT_SUMMARY_MONTHS = 3
MAX_SUMMARY_MONTHS = 12
SPENDING_WINDOW_DAYS = 180
CENT = Decimal("0.01")
ZERO = Decimal("0.00")
RECURRING_NOTE = "Merchant names are shown only to you and are never sent to the advice model."
REVIEW_ELIGIBLE_CATEGORIES = frozenset({"streaming", "gaming"})
FREQUENCY_MULTIPLIERS: dict[str, Decimal] = {
    "WEEKLY": Decimal("4.33"),
    "BIWEEKLY": Decimal("2.17"),
    "SEMI_MONTHLY": Decimal("2"),
    "MONTHLY": Decimal("1"),
    "ANNUALLY": Decimal("0.0833333333333333333333333333"),
}
ANNUAL_DIVISOR = Decimal("12")

WARNING_PARTIAL_FAILURE = "Some bank connections could not be refreshed; totals may be incomplete."
WARNING_PAGE_LIMIT = (
    "Transaction history was too large to load completely; totals may be incomplete."
)
WARNING_NON_USD = "Non-USD transactions were excluded."
WARNING_REFRESH_PENDING = "Bank data changed recently; refresh to update totals."
WARNING_TIMEOUT = "Refreshing bank data took too long; showing the latest available totals."


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _money(value: Decimal) -> float:
    return float(_quantize(value))


def _dedupe_warnings(warnings: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for warning in warnings:
        if warning and warning not in seen:
            seen.add(warning)
            result.append(warning)
    return result


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _summary_months(today: date, months: int) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    current = (today.year, today.month)
    full_months = [_add_months(current[0], current[1], -offset) for offset in range(months, 0, -1)]
    return full_months, current


def _summary_period_bounds(today: date, months: int) -> tuple[date, date]:
    full_months, _ = _summary_months(today, months)
    year, month = full_months[0]
    return date(year, month, 1), today


@dataclass(frozen=True)
class AggregationResult:
    monthly_totals: dict[tuple[date, str], Decimal]
    has_non_usd: bool


def aggregate_spend_txns(
    transactions: Iterable[SpendTxn],
    *,
    today: date,
    window_days: int = SPENDING_WINDOW_DAYS,
) -> AggregationResult:
    """Filter, deduplicate, categorize, and net transactions in memory."""

    window_start = today - timedelta(days=window_days)
    seen_ids: set[str] = set()
    raw_totals: dict[tuple[date, str], Decimal] = {}
    has_non_usd = False

    for txn in transactions:
        if txn.pending:
            continue
        if txn.currency != "USD":
            has_non_usd = True
            continue
        if txn.date < window_start or txn.date > today:
            continue
        if txn.id in seen_ids:
            continue
        seen_ids.add(txn.id)
        if is_excluded_transaction(
            pfc_detailed=txn.pfc_detailed,
            pfc_primary=txn.pfc_primary,
            legacy_category=txn.legacy_category,
        ):
            continue
        spec = categorize_fields(
            pfc_detailed=txn.pfc_detailed,
            pfc_primary=txn.pfc_primary,
            legacy_category=txn.legacy_category,
            confidence=txn.confidence,
        )
        period_start = txn.date.replace(day=1)
        key = (period_start, spec.key)
        raw_totals[key] = raw_totals.get(key, ZERO) + txn.amount

    monthly_totals: dict[tuple[date, str], Decimal] = {}
    for key in sorted(raw_totals):
        total = raw_totals[key]
        if total < ZERO:
            total = ZERO
        monthly_totals[key] = _quantize(total)
    return AggregationResult(monthly_totals=monthly_totals, has_non_usd=has_non_usd)


@dataclass(frozen=True)
class _ItemSyncOutcome:
    transactions: tuple[SpendTxn, ...] = ()
    truncated: bool = False
    failed: bool = False


@dataclass(frozen=True)
class _ItemRecurringOutcome:
    streams: tuple[RecurringStream, ...] = ()
    failed: bool = False


class SpendingService:
    def __init__(
        self,
        *,
        spending_store: SpendingStore,
        plaid_store: PlaidStore,
        gateway: PlaidGateway,
        cipher: TokenCipher,
        cache: SpendingCache,
        summary_ttl_seconds: float = 6 * 60 * 60,
        recurring_ttl_seconds: float = 5 * 60,
        refresh_limit_per_hour: int = 10,
        plaid_refresh_min_interval_seconds: float = 60 * 60,
        timeout_seconds: float = 30.0,
        rate_limit_enabled: bool = True,
        window_days: int = SPENDING_WINDOW_DAYS,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._spending_store = spending_store
        self._plaid_store = plaid_store
        self._gateway = gateway
        self._cipher = cipher
        self._cache = cache
        self._summary_ttl_seconds = summary_ttl_seconds
        self._recurring_ttl_seconds = recurring_ttl_seconds
        self._refresh_limit_per_hour = refresh_limit_per_hour
        self._plaid_refresh_min_interval_seconds = plaid_refresh_min_interval_seconds
        self._timeout_seconds = timeout_seconds
        self._rate_limit_enabled = rate_limit_enabled
        self._window_days = window_days
        self._now = now or (lambda: datetime.now(UTC))

    def _today(self, now: datetime) -> date:
        if now.tzinfo is not None:
            return now.astimezone(UTC).date()
        return now.date()

    def _enforce_rate_limit(self, user_id: UUID) -> None:
        if not self._rate_limit_enabled:
            return
        retry_after = self._cache.check_refresh_rate_limit(
            user_id,
            limit=self._refresh_limit_per_hour,
            window_seconds=3600.0,
        )
        if retry_after is not None:
            headers = {"Retry-After": str(max(1, math.ceil(retry_after)))}
            raise AppError(
                429,
                "rate_limited",
                "Too many refresh requests. Please try again later.",
                headers=headers,
            )

    # Manual refresh --------------------------------------------------------
    async def refresh(self, user: LocalUser) -> SpendingSummaryResponse:
        self._enforce_rate_limit(user.id)
        return await self._refresh_impl(user, months=DEFAULT_SUMMARY_MONTHS)

    def handle_connect(self, user: LocalUser) -> None:
        """New bank data invalidates cached aggregates until the next refresh."""

        self._cache.invalidate_user(user.id)

    async def _refresh_impl(
        self,
        user: LocalUser,
        *,
        months: int,
    ) -> SpendingSummaryResponse:
        now = self._now()
        today = self._today(now)
        records = await self._plaid_store.list_for_user(user.id)
        if not records:
            await self._spending_store.delete_for_user(user.id)
            self._cache.invalidate_summary(user.id)
            self._cache.invalidate_recurring(user.id)
            self._cache.clear_summary_dirty(user.id)
            response = self._build_summary(
                [],
                months=months,
                today=today,
                stale=False,
                warnings=[],
                fallback_now=now,
            )
            self._cache.set_summary(
                user.id,
                months,
                response,
                ttl_seconds=self._summary_ttl_seconds,
            )
            return response

        try:
            async with asyncio.timeout(self._timeout_seconds):
                outcomes = await asyncio.gather(*(self._sync_item(record) for record in records))
        except PlaidNotConfiguredError:
            raise not_configured_error() from None
        except TimeoutError:
            return await self._timeout_fallback(user, months=months, today=today, now=now)

        all_transactions: list[SpendTxn] = []
        had_failure = False
        truncated = False
        for outcome in outcomes:
            if outcome.failed:
                had_failure = True
            if outcome.truncated:
                truncated = True
            all_transactions.extend(outcome.transactions)

        synced_ids = [
            record.id
            for record, outcome in zip(records, outcomes, strict=True)
            if not outcome.failed
        ]
        if synced_ids:
            await self._plaid_store.mark_synced(
                synced_ids,
                user_id=user.id,
                synced_at=now,
            )

        warnings: list[str] = []
        if had_failure:
            warnings.append(WARNING_PARTIAL_FAILURE)
        if truncated:
            warnings.append(WARNING_PAGE_LIMIT)

        aggregation = aggregate_spend_txns(
            all_transactions,
            today=today,
            window_days=self._window_days,
        )
        if aggregation.has_non_usd:
            warnings.append(WARNING_NON_USD)

        stale = had_failure or truncated
        snapshot_rows: list[NewSpendingSnapshotRow] = []
        for (period_start, category_key), total in aggregation.monthly_totals.items():
            _, period_end = _month_bounds(period_start.year, period_start.month)
            snapshot_rows.append(
                NewSpendingSnapshotRow(
                    period_start=period_start,
                    period_end=period_end,
                    category_key=category_key,
                    total_amount=total,
                    currency="USD",
                )
            )

        window_start_month = (today - timedelta(days=self._window_days)).replace(day=1)
        await self._spending_store.replace_window(
            user_id=user.id,
            from_period_start=window_start_month,
            rows=snapshot_rows,
            computed_at=now,
        )
        self._cache.invalidate_recurring(user.id)

        period_start, _ = _summary_period_bounds(today, months)
        current_month_start = today.replace(day=1)
        stored_rows = await self._spending_store.list_for_user(
            user.id,
            start_period=period_start,
            end_period=current_month_start,
        )
        self._cache.invalidate_summary(user.id)
        response = self._build_summary(
            stored_rows,
            months=months,
            today=today,
            stale=stale,
            warnings=_dedupe_warnings(warnings),
            fallback_now=now,
        )
        self._cache.set_summary(
            user.id,
            months,
            response,
            ttl_seconds=self._summary_ttl_seconds,
        )
        if stale:
            self._cache.mark_summary_dirty(user.id)
        else:
            self._cache.clear_summary_dirty(user.id)
        return response

    async def _sync_item(self, record: PlaidItemRecord) -> _ItemSyncOutcome:
        try:
            access_token = self._cipher.decrypt(
                record.token,
                aad=token_aad(record.user_id, record.plaid_item_id),
            )
        except TokenDecryptionError:
            logger.error("Stored Plaid token could not be decrypted during spending sync")
            return _ItemSyncOutcome(failed=True)

        try:
            if self._cache.allow_plaid_refresh(
                record.id,
                min_interval_seconds=self._plaid_refresh_min_interval_seconds,
            ):
                try:
                    await self._gateway.refresh_transactions(access_token)
                except PlaidGatewayError as exc:
                    # The refresh trigger is best-effort; sync may still return
                    # the latest transactions already held by Plaid.
                    logger.warning("Plaid transaction refresh trigger failed: %s", exc.kind)
            result = await self._gateway.sync_transactions(access_token)
        except PlaidNotConfiguredError:
            raise
        except PlaidGatewayError as exc:
            logger.warning("Plaid transaction sync failed: %s", exc.kind)
            return _ItemSyncOutcome(failed=True)
        finally:
            del access_token
        return _ItemSyncOutcome(
            transactions=result.transactions,
            truncated=result.truncated,
        )

    async def _timeout_fallback(
        self,
        user: LocalUser,
        *,
        months: int,
        today: date,
        now: datetime,
    ) -> SpendingSummaryResponse:
        period_start, _ = _summary_period_bounds(today, months)
        current_month_start = today.replace(day=1)
        rows = await self._spending_store.list_for_user(
            user.id,
            start_period=period_start,
            end_period=current_month_start,
        )
        self._cache.invalidate_summary(user.id)
        response = self._build_summary(
            rows,
            months=months,
            today=today,
            stale=True,
            warnings=[WARNING_TIMEOUT],
            fallback_now=now,
        )
        self._cache.set_summary(
            user.id,
            months,
            response,
            ttl_seconds=self._summary_ttl_seconds,
        )
        self._cache.mark_summary_dirty(user.id)
        return response

    # Summary ---------------------------------------------------------------
    async def get_summary(self, user: LocalUser, *, months: int) -> SpendingSummaryResponse:
        if months < 1 or months > MAX_SUMMARY_MONTHS:
            raise AppError(422, "validation_error", "months must be between 1 and 12.")
        cached = self._cache.get_summary(user.id, months)
        if cached is not None:
            return cached

        now = self._now()
        today = self._today(now)
        period_start, _ = _summary_period_bounds(today, months)
        current_month_start = today.replace(day=1)
        rows = await self._spending_store.list_for_user(
            user.id,
            start_period=period_start,
            end_period=current_month_start,
        )
        stale = self._cache.is_summary_dirty(user.id)
        warnings = [WARNING_REFRESH_PENDING] if stale else []
        response = self._build_summary(
            rows,
            months=months,
            today=today,
            stale=stale,
            warnings=warnings,
            fallback_now=now,
        )
        self._cache.set_summary(
            user.id,
            months,
            response,
            ttl_seconds=self._summary_ttl_seconds,
        )
        return response

    def _build_summary(
        self,
        rows: Sequence[SpendingSnapshotRecord],
        *,
        months: int,
        today: date,
        stale: bool,
        warnings: list[str],
        fallback_now: datetime,
    ) -> SpendingSummaryResponse:
        full_months, current_month = _summary_months(today, months)
        all_months = [*full_months, current_month]
        full_month_set = set(full_months)
        month_set = set(all_months)

        category_period_totals: dict[str, Decimal] = {}
        category_full_totals: dict[str, Decimal] = {}
        month_buckets: dict[tuple[int, int], dict[CategoryBucket, Decimal]] = {
            year_month: {
                CategoryBucket.essential: ZERO,
                CategoryBucket.flexible: ZERO,
                CategoryBucket.other: ZERO,
            }
            for year_month in all_months
        }

        for row in rows:
            year_month = (row.period_start.year, row.period_start.month)
            if year_month not in month_set:
                continue
            amount = Decimal(row.total_amount)
            if amount <= ZERO:
                continue
            spec = category_spec(row.category_key)
            category_period_totals[spec.key] = category_period_totals.get(spec.key, ZERO) + amount
            if year_month in full_month_set:
                category_full_totals[spec.key] = category_full_totals.get(spec.key, ZERO) + amount
            month_buckets[year_month][spec.bucket] += amount

        categories: list[CategorySummary] = []
        month_divisor = Decimal(months)
        for key, period_total in category_period_totals.items():
            if period_total <= ZERO:
                continue
            spec = category_spec(key)
            average = _quantize(category_full_totals.get(key, ZERO) / month_divisor)
            categories.append(
                CategorySummary(
                    key=spec.key,
                    label=spec.label,
                    bucket=spec.bucket,
                    monthly_average=_money(average),
                    protected=spec.protected,
                )
            )
        categories.sort(key=lambda item: (-item.monthly_average, item.key))

        total_essentials = ZERO
        total_flexible = ZERO
        total_other = ZERO
        monthly: list[MonthlySpending] = []
        for year_month in all_months:
            buckets = month_buckets[year_month]
            essentials = buckets[CategoryBucket.essential]
            flexible = buckets[CategoryBucket.flexible]
            other = buckets[CategoryBucket.other]
            total_essentials += essentials
            total_flexible += flexible
            total_other += other
            month_label = f"{year_month[0]:04d}-{year_month[1]:02d}"
            monthly.append(
                MonthlySpending(
                    month=month_label,
                    spending=_money(essentials + flexible + other),
                    essentials=_money(essentials),
                    flexible=_money(flexible),
                )
            )

        start_date, end_date = _summary_period_bounds(today, months)
        computed_at = max(row.computed_at for row in rows) if rows else fallback_now
        return SpendingSummaryResponse(
            period=SpendingPeriod(start=start_date, end=end_date, months=months),
            currency="USD",
            totals=SpendingTotals(
                spending=_money(total_essentials + total_flexible + total_other),
                essentials=_money(total_essentials),
                flexible=_money(total_flexible),
            ),
            categories=categories,
            monthly=monthly,
            computed_at=computed_at,
            stale=stale,
            warnings=_dedupe_warnings(warnings),
        )

    # Recurring services ----------------------------------------------------
    async def get_recurring(self, user: LocalUser) -> RecurringResponse:
        cached = self._cache.get_recurring(user.id)
        if cached is not None:
            return cached

        records = await self._plaid_store.list_for_user(user.id)
        if not records:
            response = RecurringResponse(services=[], buckets=[], note=RECURRING_NOTE)
            self._cache.set_recurring(
                user.id,
                response,
                ttl_seconds=self._recurring_ttl_seconds,
            )
            return response

        try:
            async with asyncio.timeout(self._timeout_seconds):
                outcomes = await asyncio.gather(
                    *(self._streams_for_item(record) for record in records)
                )
        except PlaidNotConfiguredError:
            raise not_configured_error() from None
        except TimeoutError:
            logger.warning("Plaid recurring lookup timed out")
            return RecurringResponse(services=[], buckets=[], note=RECURRING_NOTE)

        seen_stream_ids: set[str] = set()
        services: list[RecurringService] = []
        bucket_counts: dict[str, int] = {}
        bucket_totals: dict[str, Decimal] = {}
        had_failure = False

        for outcome in outcomes:
            if outcome.failed:
                had_failure = True
                continue
            for stream in outcome.streams:
                if not stream.is_active:
                    continue
                if stream.currency != "USD":
                    continue
                if stream.amount <= ZERO:
                    continue
                frequency = stream.frequency.upper()
                if frequency == "ANNUALLY":
                    monthly_amount = stream.amount / ANNUAL_DIVISOR
                else:
                    multiplier = FREQUENCY_MULTIPLIERS.get(frequency)
                    if multiplier is None:
                        continue
                    monthly_amount = stream.amount * multiplier
                monthly_amount = _quantize(monthly_amount)
                if stream.stream_id in seen_stream_ids:
                    continue
                seen_stream_ids.add(stream.stream_id)

                spec = categorize_fields(
                    pfc_detailed=stream.pfc_detailed,
                    pfc_primary=stream.pfc_primary,
                    legacy_category=stream.legacy_category,
                    confidence=stream.confidence,
                )
                service_id = (
                    "rec_"
                    + hashlib.sha256(f"{user.id}:{stream.stream_id}".encode()).hexdigest()[:16]
                )
                services.append(
                    RecurringService(
                        id=service_id,
                        merchant=stream.merchant[:200],
                        monthly_amount=_money(monthly_amount),
                        frequency=frequency,
                        category_key=spec.key,
                        last_charged=stream.last_charged,
                        review_eligible=spec.key in REVIEW_ELIGIBLE_CATEGORIES,
                    )
                )
                bucket_counts[spec.key] = bucket_counts.get(spec.key, 0) + 1
                bucket_totals[spec.key] = bucket_totals.get(spec.key, ZERO) + monthly_amount

        services.sort(key=lambda item: (-item.monthly_amount, item.id))
        buckets = [
            RecurringBucket(
                service_type=service_type,
                count=bucket_counts[service_type],
                monthly_total=_money(bucket_totals[service_type]),
            )
            for service_type in sorted(bucket_totals)
        ]
        response = RecurringResponse(services=services, buckets=buckets, note=RECURRING_NOTE)
        if not had_failure:
            self._cache.set_recurring(
                user.id,
                response,
                ttl_seconds=self._recurring_ttl_seconds,
            )
        return response

    async def _streams_for_item(self, record: PlaidItemRecord) -> _ItemRecurringOutcome:
        try:
            access_token = self._cipher.decrypt(
                record.token,
                aad=token_aad(record.user_id, record.plaid_item_id),
            )
        except TokenDecryptionError:
            logger.error("Stored Plaid token could not be decrypted during recurring lookup")
            return _ItemRecurringOutcome(failed=True)

        try:
            streams = await self._gateway.get_recurring_transactions(access_token)
        except PlaidNotConfiguredError:
            raise
        except PlaidGatewayError as exc:
            logger.warning("Plaid recurring lookup failed: %s", exc.kind)
            return _ItemRecurringOutcome(failed=True)
        finally:
            del access_token
        return _ItemRecurringOutcome(streams=streams)

    # Disconnect ------------------------------------------------------------
    async def handle_disconnect(
        self,
        user: LocalUser,
        *,
        item_id: UUID | None = None,
    ) -> None:
        if item_id is not None:
            self._cache.forget_item(item_id)
        self._cache.invalidate_user(user.id)
        remaining = await self._plaid_store.list_for_user(user.id)
        if not remaining:
            await self._spending_store.delete_for_user(user.id)
            self._cache.clear_summary_dirty(user.id)
            return
        try:
            response = await self._refresh_impl(user, months=DEFAULT_SUMMARY_MONTHS)
        except AppError:
            # Never keep totals that may include the disconnected item when the
            # remaining items cannot be reached to recompute.
            await self._spending_store.delete_for_user(user.id)
            self._cache.invalidate_summary(user.id)
            self._cache.mark_summary_dirty(user.id)
            logger.warning("Spending recompute after disconnect was unavailable")
            return
        if WARNING_TIMEOUT in response.warnings:
            # A timed-out recompute fell back to existing snapshots, which may
            # still contain the disconnected item's totals.
            await self._spending_store.delete_for_user(user.id)
            self._cache.invalidate_summary(user.id)
            self._cache.mark_summary_dirty(user.id)
            logger.warning("Spending recompute after disconnect timed out")


async def get_spending_store(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SpendingStore:
    return SqlAlchemySpendingStore(session)


@lru_cache
def get_spending_cache() -> SpendingCache:
    return SpendingCache()


def get_spending_clock() -> Callable[[], datetime]:
    return lambda: datetime.now(UTC)


async def get_spending_service(
    spending_store: Annotated[SpendingStore, Depends(get_spending_store)],
    plaid_store: Annotated[PlaidStore, Depends(get_plaid_store)],
    gateway: Annotated[PlaidGateway, Depends(get_plaid_gateway)],
    cipher: Annotated[TokenCipher, Depends(get_token_cipher)],
    cache: Annotated[SpendingCache, Depends(get_spending_cache)],
    clock: Annotated[Callable[[], datetime], Depends(get_spending_clock)],
) -> SpendingService:
    settings = get_settings()
    return SpendingService(
        spending_store=spending_store,
        plaid_store=plaid_store,
        gateway=gateway,
        cipher=cipher,
        cache=cache,
        summary_ttl_seconds=settings.spending_cache_ttl_seconds,
        recurring_ttl_seconds=settings.recurring_cache_ttl_seconds,
        refresh_limit_per_hour=settings.spending_refresh_limit_per_hour,
        plaid_refresh_min_interval_seconds=settings.plaid_refresh_min_interval_seconds,
        rate_limit_enabled=settings.rate_limit_enabled,
        window_days=settings.snapshot_retention_days,
        now=clock,
    )

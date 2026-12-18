"""AI advice orchestration with strict privacy, caching, and fail-closed safety.

Only allowlisted flexible-spending category totals and generic recurring
buckets are serialized into the model payload. Output is validated
deterministically before persistence or response construction.
"""

import asyncio
import calendar
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.errors import AppError
from app.core.rate_limit import SlidingWindowRateLimiter, rate_limit_error
from app.db.session import get_session
from app.models.advice_feedback import AdviceFeedbackAction
from app.models.advice_run import AdviceRunStatus
from app.schemas.advice import (
    DISCLAIMER,
    AdviceDraft,
    AdvicePayload,
    AdvicePayloadCategory,
    AdvicePayloadPeriod,
    AdvicePayloadRecurringBucket,
    AdvicePeriod,
    AdviceResponse,
    StoredAdvice,
    stored_advice_from_output,
)
from app.services.advice_prompt import (
    build_system_prompt,
    build_user_prompt,
)
from app.services.advice_store import (
    AdviceRunRecord,
    AdviceStore,
    NewAdviceFeedback,
    NewAdviceRun,
)
from app.services.advice_validator import (
    FALLBACK_ADVICE,
    ValidationResult,
    validate_advice,
)
from app.services.categorization import category_spec
from app.services.llm import AdviceModel, LLMError, OpenAIAdviceModel, UnavailableAdviceModel
from app.services.policy import ADVICE_ELIGIBLE
from app.services.spending_service import (
    SpendingService,
    get_spending_service,
    get_spending_store,
)
from app.services.spending_store import SpendingStore
from app.services.users import LocalUser

logger = logging.getLogger(__name__)

ADVICE_FULL_MONTHS = 3
MIN_HISTORY_DAYS = 30
MIN_ELIGIBLE_FLEXIBLE_AVERAGE = Decimal("50")
MIN_CATEGORY_AVERAGE = Decimal("20")
STALE_CACHE_DAYS = 7
SUPPRESSION_DAYS = 30
DAILY_GENERATION_WINDOW_SECONDS = 24 * 60 * 60
FEEDBACK_WINDOW_SECONDS = 60 * 60
CENT = Decimal("0.01")
ZERO = Decimal("0.00")

SUPPORTIVE_NO_CATEGORIES = (
    "You're covering the essentials, and that's what matters most. We'll keep your "
    "preferences in mind—no pressure. Check back anytime."
)
SUPPORTIVE_TIGHT_BUDGET = (
    "You're covering the essentials, and that's what matters most. There isn't much "
    "flexible spending to work with right now—no pressure. Check back anytime."
)
SUPPORTIVE_TIGHT_SHIP = (
    "You're covering the essentials, and you're already running a tight ship on "
    "flexible spending. No ideas right now—no pressure. Check back later."
)


class _ModelUnavailableError(Exception):
    pass


class _DraftParseError(Exception):
    pass


@dataclass(frozen=True)
class AdviceComputation:
    payload: AdvicePayload
    period_start: date
    period_end: date
    input_hash: str


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _money(value: Decimal) -> float:
    return float(_quantize(value))


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _full_months(today: date, count: int = ADVICE_FULL_MONTHS) -> list[tuple[int, int]]:
    current = (today.year, today.month)
    return [_add_months(current[0], current[1], -offset) for offset in range(count, 0, -1)]


def _period_bounds(today: date, count: int = ADVICE_FULL_MONTHS) -> tuple[date, date]:
    months = _full_months(today, count)
    start_year, start_month = months[0]
    end_year, end_month = months[-1]
    return (
        date(start_year, start_month, 1),
        date(end_year, end_month, calendar.monthrange(end_year, end_month)[1]),
    )


def _canonical_hash(payload: AdvicePayload) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


def _today(now: datetime) -> date:
    if now.tzinfo is not None:
        return now.astimezone(UTC).date()
    return now.date()


class AdviceService:
    def __init__(
        self,
        *,
        advice_store: AdviceStore,
        spending_store: SpendingStore,
        spending_service: SpendingService,
        model: AdviceModel,
        rate_limiter: SlidingWindowRateLimiter | None = None,
        cache_ttl_hours: float = 24.0,
        daily_generation_limit: int = 5,
        feedback_limit_per_hour: int = 60,
        rate_limit_enabled: bool = True,
        window_days: int = 180,
        timeout_seconds: float = 20.0,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._advice_store = advice_store
        self._spending_store = spending_store
        self._spending_service = spending_service
        self._model = model
        self._rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        self._cache_ttl_hours = cache_ttl_hours
        self._daily_generation_limit = daily_generation_limit
        self._feedback_limit_per_hour = feedback_limit_per_hour
        self._rate_limit_enabled = rate_limit_enabled
        self._window_days = window_days
        self._timeout_seconds = timeout_seconds
        self._now = now or (lambda: datetime.now(UTC))
        self._in_flight: set[UUID] = set()

    # Generation ------------------------------------------------------------
    async def generate(self, user: LocalUser) -> AdviceResponse:
        if user.id in self._in_flight:
            raise AppError(
                409,
                "advice_in_progress",
                "Ideas are already being prepared. Please try again in a moment.",
            )
        self._in_flight.add(user.id)
        try:
            return await self._generate_impl(user)
        finally:
            self._in_flight.discard(user.id)

    async def _generate_impl(self, user: LocalUser) -> AdviceResponse:
        now = self._now()
        today = _today(now)

        settings = await self._advice_store.get_settings(user.id)
        if settings is not None and not settings.advice_enabled:
            raise AppError(409, "advice_disabled", "Ideas are paused in your settings.")

        dismissed = await self._advice_store.recent_feedback_categories(
            user.id,
            action=AdviceFeedbackAction.not_for_me,
            since=now - timedelta(days=SUPPRESSION_DAYS),
        )
        computation = await self._compute(user, today=today, dismissed=dismissed)
        payload = computation.payload

        cached = await self._advice_store.find_cached_run(
            user_id=user.id,
            period_start=computation.period_start,
            period_end=computation.period_end,
            input_hash=computation.input_hash,
            now=now,
        )
        if cached is not None:
            return self._to_response(cached, stale=False)

        # Deterministic paths that never call the AI and never consume quota.
        if not payload.categories:
            stored = StoredAdvice(encouragement=SUPPORTIVE_NO_CATEGORIES, suggestions=[])
            return await self._persist(
                user,
                computation,
                stored=stored,
                status=AdviceRunStatus.completed,
                model_name="policy",
                now=now,
            )
        if Decimal(str(payload.eligible_flexible_monthly_average)) < (
            MIN_ELIGIBLE_FLEXIBLE_AVERAGE
        ):
            stored = StoredAdvice(encouragement=SUPPORTIVE_TIGHT_BUDGET, suggestions=[])
            return await self._persist(
                user,
                computation,
                stored=stored,
                status=AdviceRunStatus.completed,
                model_name="policy",
                now=now,
            )
        if max(category.monthly_average for category in payload.categories) < float(
            MIN_CATEGORY_AVERAGE
        ):
            stored = StoredAdvice(encouragement=SUPPORTIVE_TIGHT_SHIP, suggestions=[])
            return await self._persist(
                user,
                computation,
                stored=stored,
                status=AdviceRunStatus.completed,
                model_name="policy",
                now=now,
            )

        self._enforce_generation_rate_limit(user.id)
        generated = await self._generate_validated_advice(payload)
        if generated is None:
            stale = await self._advice_store.find_stale_run(
                user.id,
                created_after=now - timedelta(days=STALE_CACHE_DAYS),
                before=now,
            )
            if stale is not None:
                return self._to_response(stale, stale=True)
            return await self._persist(
                user,
                computation,
                stored=FALLBACK_ADVICE,
                status=AdviceRunStatus.fallback,
                model_name=self._model.model_name or "unavailable",
                now=now,
            )
        return await self._persist(
            user,
            computation,
            stored=generated,
            status=AdviceRunStatus.completed,
            model_name=self._model.model_name or "unknown",
            now=now,
        )

    def _enforce_generation_rate_limit(self, user_id: UUID) -> None:
        if not self._rate_limit_enabled:
            return
        retry_after = self._rate_limiter.check(
            user_id,
            bucket="advice_generation",
            limit=self._daily_generation_limit,
            window_seconds=DAILY_GENERATION_WINDOW_SECONDS,
        )
        if retry_after is not None:
            raise rate_limit_error(
                retry_after,
                "You've checked a few times today. Try again tomorrow.",
            )

    def _enforce_feedback_rate_limit(self, user_id: UUID) -> None:
        if not self._rate_limit_enabled:
            return
        retry_after = self._rate_limiter.check(
            user_id,
            bucket="advice_feedback",
            limit=self._feedback_limit_per_hour,
            window_seconds=FEEDBACK_WINDOW_SECONDS,
        )
        if retry_after is not None:
            raise rate_limit_error(
                retry_after,
                "Too many feedback requests. Please try again later.",
            )

    async def _generate_validated_advice(self, payload: AdvicePayload) -> StoredAdvice | None:
        system_prompt = build_system_prompt()
        user_prompt = build_user_prompt(payload)
        retry_used = False

        draft: AdviceDraft | None
        try:
            draft = await self._request_draft(system_prompt, user_prompt)
        except _DraftParseError:
            retry_used = True
            try:
                draft = await self._request_draft(
                    system_prompt,
                    user_prompt + "\n\nReturn only valid JSON matching the schema.",
                )
            except (_DraftParseError, _ModelUnavailableError):
                draft = None
        except _ModelUnavailableError:
            draft = None

        if draft is None:
            return None

        result: ValidationResult = validate_advice(draft, payload)
        if result.all_dropped and not retry_used:
            retry_used = True
            reasons = "; ".join(result.violations) or "invalid suggestion"
            repair_prompt = (
                user_prompt
                + "\n\nPrevious attempt was rejected for: "
                + reasons
                + ". Return only valid JSON matching the schema."
            )
            try:
                repaired = await self._request_draft(system_prompt, repair_prompt)
            except (_DraftParseError, _ModelUnavailableError):
                return None
            result = validate_advice(repaired, payload)

        if result.all_dropped or not result.advice.suggestions:
            return None
        return result.advice

    async def _request_draft(self, system_prompt: str, user_prompt: str) -> AdviceDraft:
        try:
            async with asyncio.timeout(self._timeout_seconds):
                raw = await self._model.generate(system_prompt, user_prompt)
        except (LLMError, TimeoutError):
            raise _ModelUnavailableError from None
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise _DraftParseError
            return AdviceDraft.model_validate(parsed)
        except (ValueError, TypeError, ValidationError):
            raise _DraftParseError from None

    async def _persist(
        self,
        user: LocalUser,
        computation: AdviceComputation,
        *,
        stored: StoredAdvice,
        status: AdviceRunStatus,
        model_name: str,
        now: datetime,
    ) -> AdviceResponse:
        record = await self._advice_store.create_run(
            NewAdviceRun(
                user_id=user.id,
                period_start=computation.period_start,
                period_end=computation.period_end,
                status=status,
                input_hash=computation.input_hash,
                output_json=stored.model_dump(mode="json"),
                model=model_name or "unknown",
                created_at=now,
                expires_at=now + timedelta(hours=self._cache_ttl_hours),
            )
        )
        return self._to_response(record, stale=False)

    # Payload construction --------------------------------------------------
    async def _compute(
        self,
        user: LocalUser,
        *,
        today: date,
        dismissed: set[str],
    ) -> AdviceComputation:
        window_start = (today - timedelta(days=self._window_days)).replace(day=1)
        current_month = today.replace(day=1)
        rows = await self._spending_store.list_for_user(
            user.id,
            start_period=window_start,
            end_period=current_month,
        )
        positive_rows = [row for row in rows if Decimal(row.total_amount) > ZERO]
        if not positive_rows:
            raise AppError(
                422,
                "insufficient_data",
                "We need a little more spending history before sharing ideas.",
            )
        oldest_period = min(row.period_start for row in positive_rows)
        if (today - oldest_period).days < MIN_HISTORY_DAYS:
            raise AppError(
                422,
                "insufficient_data",
                "We need a little more spending history before sharing ideas.",
            )

        full_months = _full_months(today)
        full_month_starts = {date(year, month, 1) for year, month in full_months}
        full_month_labels = [f"{year:04d}-{month:02d}" for year, month in full_months]
        period_start, period_end = _period_bounds(today)

        full_totals: dict[str, Decimal] = {}
        current_totals: dict[str, Decimal] = {}
        for row in positive_rows:
            if row.category_key not in ADVICE_ELIGIBLE or row.category_key in dismissed:
                continue
            amount = Decimal(row.total_amount)
            if row.period_start in full_month_starts:
                full_totals[row.category_key] = full_totals.get(row.category_key, ZERO) + amount
            elif row.period_start == current_month:
                current_totals[row.category_key] = (
                    current_totals.get(row.category_key, ZERO) + amount
                )

        categories: list[AdvicePayloadCategory] = []
        for key in ADVICE_ELIGIBLE:
            full_total = full_totals.get(key, ZERO)
            mtd_total = current_totals.get(key, ZERO)
            if full_total <= ZERO and mtd_total <= ZERO:
                continue
            average = _quantize(full_total / Decimal(ADVICE_FULL_MONTHS))
            mtd = _quantize(mtd_total)
            categories.append(
                AdvicePayloadCategory(
                    key=key,
                    label=category_spec(key).label,
                    monthly_average=_money(average),
                    current_month_to_date=_money(mtd),
                )
            )
        categories.sort(key=lambda item: (-item.monthly_average, item.key))
        eligible_total = _money(sum((Decimal(str(c.monthly_average)) for c in categories), ZERO))

        recurring_buckets = await self._recurring_buckets(user, dismissed=dismissed)
        payload = AdvicePayload(
            currency="USD",
            period=AdvicePayloadPeriod(
                full_months=full_month_labels,
                current_month_to_date=f"{today.year:04d}-{today.month:02d}",
            ),
            eligible_flexible_monthly_average=eligible_total,
            categories=categories,
            recurring_buckets=recurring_buckets,
        )
        return AdviceComputation(
            payload=payload,
            period_start=period_start,
            period_end=period_end,
            input_hash=_canonical_hash(payload),
        )

    async def _recurring_buckets(
        self,
        user: LocalUser,
        *,
        dismissed: set[str],
    ) -> list[AdvicePayloadRecurringBucket]:
        try:
            recurring = await self._spending_service.get_recurring(user)
        except Exception as exc:
            # Recurring buckets are supplementary; never fail advice or log data.
            logger.warning(
                "Recurring buckets unavailable for advice payload",
                extra={"error_type": type(exc).__name__},
            )
            return []
        buckets: list[AdvicePayloadRecurringBucket] = []
        for bucket in recurring.buckets:
            if bucket.service_type not in ADVICE_ELIGIBLE:
                continue
            if bucket.service_type in dismissed:
                continue
            buckets.append(
                AdvicePayloadRecurringBucket(
                    service_type=bucket.service_type,
                    label=category_spec(bucket.service_type).label,
                    count=bucket.count,
                    monthly_total=bucket.monthly_total,
                )
            )
        return buckets

    # Reads, feedback, and settings ----------------------------------------
    def _to_response(self, record: AdviceRunRecord, *, stale: bool) -> AdviceResponse:
        stored = stored_advice_from_output(record.output_json)
        return AdviceResponse(
            advice_id=record.id,
            created_at=record.created_at,
            period=AdvicePeriod(start=record.period_start, end=record.period_end),
            encouragement=stored.encouragement,
            suggestions=stored.suggestions,
            disclaimer=DISCLAIMER,
            stale=stale,
        )

    async def get_latest(self, user: LocalUser) -> AdviceResponse:
        record = await self._advice_store.find_latest_run(user.id, now=self._now())
        if record is None:
            raise AppError(404, "not_found", "No advice available yet.")
        return self._to_response(record, stale=False)

    async def get_run(self, user: LocalUser, run_id: UUID) -> AdviceResponse:
        record = await self._advice_store.get_run_owned(run_id, user.id)
        if record is None:
            raise AppError(404, "not_found", "Not found.")
        return self._to_response(record, stale=False)

    async def submit_feedback(
        self,
        user: LocalUser,
        *,
        run_id: UUID,
        suggestion_id: str,
        action: str,
    ) -> None:
        self._enforce_feedback_rate_limit(user.id)
        record = await self._advice_store.get_run_owned(run_id, user.id)
        if record is None:
            raise AppError(404, "not_found", "Not found.")
        stored = stored_advice_from_output(record.output_json)
        suggestion = next(
            (item for item in stored.suggestions if item.id == suggestion_id),
            None,
        )
        if suggestion is None:
            raise AppError(404, "not_found", "Not found.")
        await self._advice_store.create_feedback(
            NewAdviceFeedback(
                user_id=user.id,
                advice_run_id=record.id,
                suggestion_id=suggestion.id,
                category_key=suggestion.category_key,
                action=AdviceFeedbackAction(action),
                created_at=self._now(),
            )
        )

    async def get_settings(self, user: LocalUser) -> bool:
        record = await self._advice_store.get_settings(user.id)
        return record.advice_enabled if record is not None else True

    async def update_settings(self, user: LocalUser, *, advice_enabled: bool) -> bool:
        record = await self._advice_store.set_advice_enabled(
            user.id,
            advice_enabled=advice_enabled,
        )
        return record.advice_enabled


async def get_advice_store(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AdviceStore:
    from app.services.advice_store import SqlAlchemyAdviceStore

    return SqlAlchemyAdviceStore(session)


@lru_cache
def get_advice_rate_limiter() -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter()


@lru_cache
def get_advice_model() -> AdviceModel:
    settings = get_settings()
    api_key = settings.llm_api_key.get_secret_value()
    if settings.llm_provider.lower() == "openai" and api_key and settings.llm_model:
        return OpenAIAdviceModel(
            api_key=api_key,
            model=settings.llm_model,
            timeout_seconds=float(settings.llm_timeout_seconds),
        )
    return UnavailableAdviceModel()


def get_advice_clock() -> Callable[[], datetime]:
    return lambda: datetime.now(UTC)


async def get_advice_service(
    advice_store: Annotated[AdviceStore, Depends(get_advice_store)],
    spending_store: Annotated[SpendingStore, Depends(get_spending_store)],
    spending_service: Annotated[SpendingService, Depends(get_spending_service)],
    model: Annotated[AdviceModel, Depends(get_advice_model)],
    rate_limiter: Annotated[SlidingWindowRateLimiter, Depends(get_advice_rate_limiter)],
    clock: Annotated[Callable[[], datetime], Depends(get_advice_clock)],
) -> AdviceService:
    settings = get_settings()
    return AdviceService(
        advice_store=advice_store,
        spending_store=spending_store,
        spending_service=spending_service,
        model=model,
        rate_limiter=rate_limiter,
        cache_ttl_hours=float(settings.advice_cache_ttl_hours),
        daily_generation_limit=settings.advice_generations_per_day,
        feedback_limit_per_hour=settings.advice_feedback_limit_per_hour,
        rate_limit_enabled=settings.rate_limit_enabled,
        window_days=settings.snapshot_retention_days,
        timeout_seconds=float(settings.llm_timeout_seconds),
        now=clock,
    )

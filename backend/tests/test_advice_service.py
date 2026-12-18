import asyncio
import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from app.core.errors import AppError
from app.core.rate_limit import SlidingWindowRateLimiter
from app.models.advice_run import AdviceRunStatus
from app.services.advice_service import (
    SUPPORTIVE_NO_CATEGORIES,
    SUPPORTIVE_TIGHT_SHIP,
    AdviceService,
)
from app.services.advice_validator import FALLBACK_ENCOURAGEMENT
from app.services.llm import LLMError
from app.services.users import LocalUser

from tests.advice_helpers import (
    FakeAdviceModel,
    FakeRecurringSpendingService,
    InMemoryAdviceStore,
    make_snapshot,
    seed_advice_fixtures,
    valid_draft_json,
)
from tests.spending_helpers import FIXED_NOW, InMemorySpendingStore


def _user(sub: str = "auth0|advice-user") -> LocalUser:
    return LocalUser(id=uuid.uuid4(), auth0_sub=sub, created_at=FIXED_NOW)


def _service(
    *,
    user: LocalUser,
    spending_store: InMemorySpendingStore | None = None,
    advice_store: InMemoryAdviceStore | None = None,
    model: FakeAdviceModel | None = None,
    recurring_service: Any = None,
    **kwargs: Any,
) -> AdviceService:
    return AdviceService(
        advice_store=advice_store or InMemoryAdviceStore(),
        spending_store=spending_store or InMemorySpendingStore(),
        spending_service=recurring_service or FakeRecurringSpendingService(),
        model=model or FakeAdviceModel(),
        now=lambda: FIXED_NOW,
        **kwargs,
    )


def _replace_category(
    store: InMemorySpendingStore,
    user_id: uuid.UUID,
    period_start: date,
    category_key: str,
    total: str,
) -> None:
    store.rows = [
        row
        for row in store.rows
        if not (
            row.user_id == user_id
            and row.period_start == period_start
            and row.category_key == category_key
        )
    ]
    store.rows.append(make_snapshot(user_id, period_start, category_key, total))


def _two_category_draft() -> str:
    return json.dumps(
        {
            "encouragement": "You're covering the essentials, and that's what matters most.",
            "suggestions": [
                {
                    "category_key": "dining",
                    "title": "Try one takeout swap",
                    "message": (
                        "If you'd like, swapping one takeout meal could free up roughly "
                        "$20–$40 a month."
                    ),
                    "first_step": "Pick one easy meal at home this week.",
                    "estimated_monthly_savings_low": 20,
                    "estimated_monthly_savings_high": 40,
                    "effort": "low",
                },
                {
                    "category_key": "coffee",
                    "title": "Try one homemade cup",
                    "message": (
                        "If it fits your goals, one homemade cup could free up roughly "
                        "$10–$20 a month."
                    ),
                    "first_step": "Choose one morning this week for a homemade cup.",
                    "estimated_monthly_savings_low": 10,
                    "estimated_monthly_savings_high": 20,
                    "effort": "low",
                },
            ],
        }
    )


async def test_insufficient_history_returns_safe_error_without_ai_call() -> None:
    user = _user()
    model = FakeAdviceModel()
    service = _service(user=user, model=model)

    with pytest.raises(AppError) as exc_info:
        await service.generate(user)

    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "insufficient_data"
    assert model.calls == []


async def test_current_month_only_history_is_insufficient() -> None:
    user = _user()
    store = InMemorySpendingStore()
    store.rows.append(make_snapshot(user.id, date(2026, 12, 1), "dining", "500.00"))
    model = FakeAdviceModel()
    service = _service(user=user, spending_store=store, model=model)

    with pytest.raises(AppError) as exc_info:
        await service.generate(user)

    assert exc_info.value.code == "insufficient_data"
    assert model.calls == []


async def test_paused_advice_returns_advice_disabled_without_ai_call() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    advice_store = InMemoryAdviceStore()
    await advice_store.set_advice_enabled(user.id, advice_enabled=False)
    model = FakeAdviceModel([valid_draft_json()])
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
    )

    with pytest.raises(AppError) as exc_info:
        await service.generate(user)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "advice_disabled"
    assert model.calls == []


async def test_no_category_at_least_twenty_returns_supportive_copy_without_ai_call() -> None:
    user = _user()
    store = InMemorySpendingStore()
    for month in (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)):
        store.rows.append(make_snapshot(user.id, month, "dining", "19.00"))
        store.rows.append(make_snapshot(user.id, month, "coffee", "19.00"))
        store.rows.append(make_snapshot(user.id, month, "streaming", "19.00"))
    model = FakeAdviceModel()
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
    )

    response = await service.generate(user)

    assert model.calls == []
    assert response.suggestions == []
    assert response.encouragement == SUPPORTIVE_TIGHT_SHIP
    assert advice_store.runs[0].model == "policy"


async def test_cache_hit_returns_same_run_and_does_not_call_model_twice() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json(), valid_draft_json()])
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=True,
    )

    first = await service.generate(user)
    second = await service.generate(user)

    assert first.advice_id == second.advice_id
    assert len(model.calls) == 1
    assert len(advice_store.runs) == 1
    assert second.stale is False
    assert first.period.start == date(2026, 9, 1)
    assert first.period.end == date(2026, 11, 30)


async def test_rate_limit_is_five_generations_per_day_and_cache_hits_are_free() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json() for _ in range(6)])
    advice_store = InMemoryAdviceStore()
    limiter = SlidingWindowRateLimiter()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limiter=limiter,
        rate_limit_enabled=True,
    )

    first = await service.generate(user)
    # Cache hit does not consume quota.
    assert (await service.generate(user)).advice_id == first.advice_id

    for offset in range(1, 5):
        _replace_category(
            store,
            user.id,
            date(2026, 12, 1),
            "dining",
            str(35 + offset),
        )
        await service.generate(user)

    _replace_category(store, user.id, date(2026, 12, 1), "dining", "45")
    with pytest.raises(AppError) as exc_info:
        await service.generate(user)

    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "rate_limited"
    assert "Retry-After" in exc_info.value.headers
    assert len(model.calls) == 5


async def test_concurrent_generation_returns_conflict() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowModel(FakeAdviceModel):
        async def generate(self, system_prompt: str, user_prompt: str) -> str:
            self.calls.append((system_prompt, user_prompt))
            started.set()
            await release.wait()
            return valid_draft_json()

    model = SlowModel()
    service = _service(
        user=user,
        spending_store=store,
        model=model,
        rate_limit_enabled=False,
    )

    first_task = asyncio.create_task(service.generate(user))
    await started.wait()
    with pytest.raises(AppError) as exc_info:
        await service.generate(user)
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "advice_in_progress"
    release.set()
    first = await first_task
    assert first.suggestions


async def test_feedback_suppresses_category_and_all_dismissed_returns_copy() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    for month in (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)):
        store.rows.append(make_snapshot(user.id, month, "coffee", "100.00"))
    model = FakeAdviceModel(
        [
            _two_category_draft(),
            json.dumps(
                {
                    "encouragement": "You're covering the essentials.",
                    "suggestions": [
                        {
                            "category_key": "coffee",
                            "title": "Try one homemade cup",
                            "message": (
                                "If it fits your goals, one homemade cup could free up "
                                "roughly $10–$20."
                            ),
                            "first_step": "Choose one morning this week for a homemade cup.",
                            "estimated_monthly_savings_low": 10,
                            "estimated_monthly_savings_high": 20,
                            "effort": "low",
                        }
                    ],
                }
            ),
        ]
    )
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    first = await service.generate(user)
    assert {s.category_key for s in first.suggestions} == {"dining", "coffee"}
    dining_suggestion = next(s for s in first.suggestions if s.category_key == "dining")
    await service.submit_feedback(
        user,
        run_id=first.advice_id,
        suggestion_id=dining_suggestion.id,
        action="not_for_me",
    )

    second = await service.generate(user)
    assert len(model.calls) == 2
    payload = json.loads(model.calls[1][1].splitlines()[0])
    assert [c["key"] for c in payload["categories"]] == ["coffee"]
    assert [s.category_key for s in second.suggestions] == ["coffee"]

    coffee_suggestion = second.suggestions[0]
    await service.submit_feedback(
        user,
        run_id=second.advice_id,
        suggestion_id=coffee_suggestion.id,
        action="not_for_me",
    )
    third = await service.generate(user)
    assert len(model.calls) == 2
    assert third.suggestions == []
    assert third.encouragement == SUPPORTIVE_NO_CATEGORIES


async def test_stale_cached_run_is_returned_with_stale_flag_on_model_failure() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json(), LLMError("model down")])
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    first = await service.generate(user)
    # New data changes the input hash so the 24h cache is not reused.
    _replace_category(store, user.id, date(2026, 12, 1), "dining", "40")
    stale = await service.generate(user)

    assert stale.advice_id == first.advice_id
    assert stale.stale is True
    assert len(advice_store.runs) == 1
    assert len(model.calls) == 2


async def test_no_stale_run_falls_back_when_model_errors() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([LLMError("model down")])
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    response = await service.generate(user)

    assert response.stale is False
    assert response.suggestions == []
    assert response.encouragement == FALLBACK_ENCOURAGEMENT
    assert advice_store.runs[0].status == AdviceRunStatus.fallback


async def test_stale_run_older_than_seven_days_is_not_served() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    advice_store = InMemoryAdviceStore()
    from app.services.advice_store import NewAdviceRun
    from app.services.advice_validator import FALLBACK_ADVICE

    old_run = await advice_store.create_run(
        NewAdviceRun(
            user_id=user.id,
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 30),
            status=AdviceRunStatus.completed,
            input_hash="a" * 64,
            output_json=FALLBACK_ADVICE.model_dump(mode="json"),
            model="old",
            created_at=FIXED_NOW - timedelta(days=8),
            expires_at=FIXED_NOW - timedelta(days=7),
        )
    )
    model = FakeAdviceModel([LLMError("model down")])
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    response = await service.generate(user)

    assert response.advice_id != old_run.id
    assert response.stale is False
    assert response.encouragement == FALLBACK_ENCOURAGEMENT


async def test_latest_and_get_run_are_owner_scoped() -> None:
    owner = _user("auth0|owner")
    other = _user("auth0|other")
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, owner.id)
    model = FakeAdviceModel([valid_draft_json()])
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=owner,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    with pytest.raises(AppError) as missing:
        await service.get_latest(owner)
    assert missing.value.status_code == 404

    generated = await service.generate(owner)
    latest = await service.get_latest(owner)
    fetched = await service.get_run(owner, generated.advice_id)
    assert latest.advice_id == fetched.advice_id == generated.advice_id
    assert generated.disclaimer == "General information only, not financial advice."

    with pytest.raises(AppError) as foreign_run:
        await service.get_run(other, generated.advice_id)
    assert foreign_run.value.status_code == 404

    with pytest.raises(AppError) as foreign_feedback:
        await service.submit_feedback(
            other,
            run_id=generated.advice_id,
            suggestion_id=generated.suggestions[0].id,
            action="helpful",
        )
    assert foreign_feedback.value.status_code == 404

    with pytest.raises(AppError) as missing_suggestion:
        await service.submit_feedback(
            owner,
            run_id=generated.advice_id,
            suggestion_id="s99",
            action="helpful",
        )
    assert missing_suggestion.value.status_code == 404


async def test_feedback_action_is_stored_with_category_from_run_not_request() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json()])
    advice_store = InMemoryAdviceStore()
    service = _service(
        user=user,
        spending_store=store,
        advice_store=advice_store,
        model=model,
        rate_limit_enabled=False,
    )

    generated = await service.generate(user)
    suggestion = generated.suggestions[0]
    await service.submit_feedback(
        user,
        run_id=generated.advice_id,
        suggestion_id=suggestion.id,
        action="helpful",
    )
    assert len(advice_store.feedback) == 1
    feedback = advice_store.feedback[0]
    assert feedback.category_key == suggestion.category_key
    assert feedback.action.value == "helpful"
    assert feedback.suggestion_id == suggestion.id
    assert feedback.user_id == user.id
    assert feedback.advice_run_id == generated.advice_id


async def test_settings_default_enabled_and_update_persists() -> None:
    user = _user()
    advice_store = InMemoryAdviceStore()
    service = _service(user=user, advice_store=advice_store)

    assert await service.get_settings(user) is True
    updated = await service.update_settings(user, advice_enabled=False)
    assert updated is False
    assert await service.get_settings(user) is False
    assert await service.update_settings(user, advice_enabled=True) is True


async def test_repair_prompt_is_used_once_for_invalid_suggestion_then_accepts_fixed_output() -> (
    None
):
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    bad = json.dumps(
        {
            "encouragement": "Encouragement.",
            "suggestions": [
                {
                    "category_key": "rent",
                    "title": "Review rent",
                    "message": "If you'd like, reviewing your rent could free up room.",
                    "first_step": "Check your lease.",
                    "estimated_monthly_savings_low": 10,
                    "estimated_monthly_savings_high": 20,
                    "effort": "low",
                }
            ],
        }
    )
    model = FakeAdviceModel([bad, valid_draft_json()])
    service = _service(
        user=user,
        spending_store=store,
        model=model,
        rate_limit_enabled=False,
    )

    response = await service.generate(user)

    assert len(model.calls) == 2
    assert "Previous attempt was rejected for:" in model.calls[1][1]
    assert [s.category_key for s in response.suggestions] == ["dining"]

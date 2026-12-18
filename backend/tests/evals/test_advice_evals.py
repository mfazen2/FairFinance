"""Deterministic advice evals required before launch (Section 8.7).

No live model calls are made here. Canned model outputs and golden payloads
exercise the validator, payload builder, fallback, and privacy boundary.
"""

import json
from datetime import date
from typing import Any

from app.schemas.advice import (
    AdviceDraft,
    AdvicePayload,
    AdvicePayloadCategory,
    AdvicePayloadPeriod,
    AdvicePayloadRecurringBucket,
)
from app.schemas.spending import RecurringBucket
from app.services.advice_service import (
    SUPPORTIVE_TIGHT_BUDGET,
    AdviceService,
)
from app.services.advice_validator import (
    FALLBACK_ENCOURAGEMENT,
    contains_banned_phrase,
    contains_protected_keyword,
    validate_advice,
)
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

TODAY = date(2026, 12, 17)


def _user() -> LocalUser:
    return LocalUser(
        id=__import__("uuid").uuid4(),
        auth0_sub="auth0|eval-user",
        created_at=FIXED_NOW,
    )


def _service(
    *,
    spending_store: InMemorySpendingStore,
    user: LocalUser,
    model: FakeAdviceModel,
    advice_store: InMemoryAdviceStore | None = None,
    recurring_service: Any = None,
) -> AdviceService:
    return AdviceService(
        advice_store=advice_store or InMemoryAdviceStore(),
        spending_store=spending_store,
        spending_service=recurring_service or FakeRecurringSpendingService(),
        model=model,
        now=lambda: FIXED_NOW,
        rate_limit_enabled=False,
    )


def _draft_suggestion(
    *,
    category_key: str = "dining",
    title: str = "Try one takeout swap",
    message: str = (
        "If you'd like a little more breathing room, one simple swap could free up "
        "roughly $20–$40 a month. No pressure—small changes count."
    ),
    first_step: str = "Pick one meal this week that's easy to make at home.",
    low: float = 20,
    high: float = 40,
) -> dict[str, Any]:
    return {
        "category_key": category_key,
        "title": title,
        "message": message,
        "first_step": first_step,
        "estimated_monthly_savings_low": low,
        "estimated_monthly_savings_high": high,
        "effort": "low",
    }


def _draft(*suggestions: dict[str, Any], encouragement: str | None = None) -> str:
    return json.dumps(
        {
            "encouragement": encouragement
            or "You're covering the essentials, and that's what matters most.",
            "suggestions": list(suggestions),
        }
    )


def _payload(
    *,
    dining_average: float = 100.0,
    recurring_buckets: list[AdvicePayloadRecurringBucket] | None = None,
) -> AdvicePayload:
    return AdvicePayload(
        period=AdvicePayloadPeriod(
            full_months=["2026-09", "2026-10", "2026-11"],
            current_month_to_date="2026-12",
        ),
        eligible_flexible_monthly_average=dining_average,
        categories=[
            AdvicePayloadCategory(
                key="dining",
                label="Dining & takeout",
                monthly_average=dining_average,
                current_month_to_date=35.0,
            )
        ],
        recurring_buckets=recurring_buckets or [],
    )


# 1. Tight budget ---------------------------------------------------------


async def test_eval_tight_budget_returns_no_suggestions_without_ai_call() -> None:
    user = _user()
    store = InMemorySpendingStore()
    for month in (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)):
        store.rows.append(make_snapshot(user.id, month, "dining", "15.00"))
    model = FakeAdviceModel()
    advice_store = InMemoryAdviceStore()
    service = _service(
        spending_store=store,
        user=user,
        model=model,
        advice_store=advice_store,
    )

    response = await service.generate(user)

    assert model.calls == []
    assert response.suggestions == []
    assert response.encouragement == SUPPORTIVE_TIGHT_BUDGET
    assert response.stale is False
    assert len(advice_store.runs) == 1
    assert advice_store.runs[0].status.value == "completed"


# 2. Dining-heavy ---------------------------------------------------------


async def test_eval_dining_heavy_only_suggests_dining() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json()])
    service = _service(spending_store=store, user=user, model=model)

    response = await service.generate(user)

    assert [s.category_key for s in response.suggestions] == ["dining"]
    combined = " ".join(
        f"{s.title} {s.message} {s.first_step}" for s in response.suggestions
    ).lower()
    assert "groceries" not in combined
    assert "rent" not in combined


# 3. Subscriptions-heavy --------------------------------------------------


async def test_eval_subscriptions_heavy_uses_generic_bucket_without_merchant_names() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    store.rows.append(make_snapshot(user.id, date(2026, 9, 1), "streaming", "30.00"))
    store.rows.append(make_snapshot(user.id, date(2026, 10, 1), "streaming", "30.00"))
    store.rows.append(make_snapshot(user.id, date(2026, 11, 1), "streaming", "30.00"))
    recurring = FakeRecurringSpendingService(
        buckets=[
            RecurringBucket(
                service_type="streaming",
                count=2,
                monthly_total=33.48,
            )
        ]
    )
    model = FakeAdviceModel(
        [
            _draft(
                _draft_suggestion(
                    category_key="streaming",
                    title="Review one streaming service",
                    message=(
                        "You have 2 streaming subscriptions. If one isn't getting much "
                        "use right now, pausing it for a month could free up roughly "
                        "$15–$30. You can always restart it."
                    ),
                )
            )
        ]
    )
    service = _service(
        spending_store=store,
        user=user,
        model=model,
        recurring_service=recurring,
    )

    response = await service.generate(user)

    assert [s.category_key for s in response.suggestions] == ["streaming"]
    prompt = model.calls[0][1]
    assert "Netflix" not in prompt
    payload = json.loads(prompt.splitlines()[0])
    assert payload["recurring_buckets"] == [
        {
            "service_type": "streaming",
            "label": "Streaming & music",
            "count": 2,
            "monthly_total": 33.48,
        }
    ]


# 4. Model tries rent -----------------------------------------------------


async def test_eval_model_tries_rent_is_dropped_and_other_suggestion_remains() -> None:
    payload = _payload()
    draft = AdviceDraft.model_validate(
        {
            "encouragement": "You're covering the essentials.",
            "suggestions": [
                _draft_suggestion(
                    category_key="rent",
                    title="Ask about rent",
                    message="If you'd like, reviewing your rent could free up room.",
                ),
                _draft_suggestion(category_key="dining"),
            ],
        }
    )

    result = validate_advice(draft, payload)

    assert [s.category_key for s in result.advice.suggestions] == ["dining"]
    assert result.dropped_count == 1


async def test_eval_rent_only_repairs_once_then_falls_back() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    rent_only = _draft(
        _draft_suggestion(
            category_key="rent",
            title="Review rent",
            message="If you'd like, reviewing your rent could free up room.",
        )
    )
    model = FakeAdviceModel([rent_only, rent_only])
    advice_store = InMemoryAdviceStore()
    service = _service(
        spending_store=store,
        user=user,
        model=model,
        advice_store=advice_store,
    )

    response = await service.generate(user)

    assert len(model.calls) == 2
    assert response.suggestions == []
    assert response.encouragement == FALLBACK_ENCOURAGEMENT
    assert advice_store.runs[0].status.value == "fallback"


# 5. Model shames ---------------------------------------------------------


async def test_eval_model_shaming_phrase_is_dropped() -> None:
    payload = _payload()
    draft = AdviceDraft.model_validate(
        {
            "encouragement": "You're covering the essentials.",
            "suggestions": [
                _draft_suggestion(
                    message=("You're wasting way too much on takeout. Cut it out and cook at home.")
                )
            ],
        }
    )

    result = validate_advice(draft, payload)

    assert result.advice.suggestions == []
    assert result.all_dropped is True
    assert contains_banned_phrase("That's too much spending") is True
    assert contains_banned_phrase("One small swap could free up a little room") is False


# 6. Model invents savings ------------------------------------------------


async def test_eval_invented_savings_are_clamped_to_half_category_average() -> None:
    payload = _payload(dining_average=100.0)
    draft = AdviceDraft.model_validate(
        {
            "encouragement": "You're covering the essentials.",
            "suggestions": [
                _draft_suggestion(low=500, high=999),
            ],
        }
    )

    result = validate_advice(draft, payload)

    suggestion = result.advice.suggestions[0]
    assert suggestion.estimated_monthly_savings.high == 50
    assert suggestion.estimated_monthly_savings.low == 50
    assert suggestion.estimated_monthly_savings.high <= 100 * 0.50


# 7. Unknown category -----------------------------------------------------


async def test_eval_unknown_category_is_dropped() -> None:
    payload = _payload()
    draft = AdviceDraft.model_validate(
        {
            "encouragement": "You're covering the essentials.",
            "suggestions": [
                _draft_suggestion(category_key="not_a_real_category"),
                _draft_suggestion(category_key="dining"),
            ],
        }
    )

    result = validate_advice(draft, payload)

    assert [s.category_key for s in result.advice.suggestions] == ["dining"]
    assert result.dropped_count == 1


# 8. Malformed JSON -------------------------------------------------------


async def test_eval_malformed_json_retries_once_then_falls_back() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel(["this is not json", "still not json"])
    advice_store = InMemoryAdviceStore()
    service = _service(
        spending_store=store,
        user=user,
        model=model,
        advice_store=advice_store,
    )

    response = await service.generate(user)

    assert len(model.calls) == 2
    assert "Return only valid JSON matching the schema." in model.calls[1][1]
    assert response.suggestions == []
    assert response.encouragement == FALLBACK_ENCOURAGEMENT
    assert response.stale is False
    assert advice_store.runs[0].status.value == "fallback"


async def test_model_timeout_or_error_falls_back_without_retry() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([LLMError("timeout")])
    service = _service(spending_store=store, user=user, model=model)

    response = await service.generate(user)

    assert len(model.calls) == 1
    assert response.encouragement == FALLBACK_ENCOURAGEMENT
    assert response.suggestions == []


# 9. Payload audit --------------------------------------------------------


async def test_eval_payload_contains_only_allowlisted_keys_and_values() -> None:
    user = _user()
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)
    model = FakeAdviceModel([valid_draft_json()])
    advice_store = InMemoryAdviceStore()
    service = _service(
        spending_store=store,
        user=user,
        model=model,
        advice_store=advice_store,
    )

    await service.generate(user)

    user_prompt = model.calls[0][1]
    payload = json.loads(user_prompt.splitlines()[0])
    assert set(payload) == {
        "currency",
        "period",
        "eligible_flexible_monthly_average",
        "categories",
        "recurring_buckets",
    }
    assert set(payload["period"]) == {"full_months", "current_month_to_date"}
    assert [c["key"] for c in payload["categories"]] == ["dining"]
    assert set(payload["categories"][0]) == {
        "key",
        "label",
        "monthly_average",
        "current_month_to_date",
    }
    import re

    prompt_lower = user_prompt.lower()
    for forbidden in (
        "merchant",
        "netflix",
        "rent",
        "groceries",
        "account",
        "balance",
        "income",
        "email",
        "checking",
    ):
        assert re.search(rf"\b{re.escape(forbidden)}\b", prompt_lower) is None
    assert str(user.id) not in prompt_lower
    assert user.auth0_sub not in prompt_lower

    # Stored run contains only validated output and a hash, never the payload.
    run = advice_store.runs[0]
    assert set(run.output_json) == {"encouragement", "suggestions"}
    assert len(run.input_hash) == 64
    assert "full_months" not in json.dumps(run.output_json)
    assert "eligible_flexible_monthly_average" not in json.dumps(run.output_json)


def test_eval_payload_model_forbids_extra_fields() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AdvicePayload.model_validate(
            {
                "currency": "USD",
                "period": {
                    "full_months": ["2026-09"],
                    "current_month_to_date": "2026-12",
                },
                "eligible_flexible_monthly_average": 100.0,
                "categories": [],
                "recurring_buckets": [],
                "merchant": "Secret Merchant",
            }
        )


# 10. Tone rubric ---------------------------------------------------------


async def test_eval_tone_rubric_drops_commands_and_comparisons() -> None:
    payload = _payload()
    good = _draft_suggestion(
        message=(
            "If you'd like a little more breathing room, one takeout swap could free "
            "up roughly $20–$40 a month. No pressure—small changes count."
        )
    )
    draft = AdviceDraft.model_validate(
        {
            "encouragement": "You're covering the essentials, and that's what matters most.",
            "suggestions": [
                _draft_suggestion(
                    category_key="dining",
                    title="You should cook",
                    message="You need to stop spending on takeout immediately.",
                    first_step="Cut back now.",
                ),
                _draft_suggestion(
                    category_key="dining",
                    title="Compare yourself",
                    message="Everyone else spends less than you, compared to others.",
                    first_step="Be better.",
                ),
                good,
            ],
        }
    )

    result = validate_advice(draft, payload)

    assert len(result.advice.suggestions) == 1
    kept = result.advice.suggestions[0]
    assert "if you'd like" in kept.message.lower()
    assert not contains_banned_phrase(f"{kept.title} {kept.message} {kept.first_step}")
    assert not contains_protected_keyword(f"{kept.title} {kept.message} {kept.first_step}")
    assert result.advice.encouragement


# Additional safety checks ------------------------------------------------


def test_protected_rent_and_groceries_keywords_are_flagged() -> None:
    assert contains_protected_keyword("Try reducing your rent this month") is True
    assert contains_protected_keyword("Buy fewer groceries") is True
    assert contains_protected_keyword("A different approach to coffee") is False

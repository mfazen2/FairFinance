import asyncio
import json
import uuid
from datetime import date
from typing import Any

import pytest
from app.schemas.advice import (
    AdviceDraft,
    AdvicePayload,
    AdvicePayloadCategory,
    AdvicePayloadPeriod,
)
from app.services.advice_service import SUPPORTIVE_TIGHT_BUDGET, AdviceService
from app.services.advice_validator import (
    FALLBACK_ENCOURAGEMENT,
    contains_banned_phrase,
    contains_protected_keyword,
    contains_url_or_contact,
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
)
from tests.spending_helpers import FIXED_NOW, InMemorySpendingStore


def _payload() -> AdvicePayload:
    return AdvicePayload(
        period=AdvicePayloadPeriod(
            full_months=["2026-09", "2026-10", "2026-11"],
            current_month_to_date="2026-12",
        ),
        eligible_flexible_monthly_average=200.0,
        categories=[
            AdvicePayloadCategory(
                key="dining",
                label="Dining & takeout",
                monthly_average=100.0,
                current_month_to_date=20.0,
            ),
            AdvicePayloadCategory(
                key="coffee",
                label="Coffee shops",
                monthly_average=100.0,
                current_month_to_date=20.0,
            ),
        ],
        recurring_buckets=[],
    )


def _suggestion(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "category_key": "dining",
        "title": "Try one takeout swap",
        "message": (
            "If you'd like, swapping one takeout meal could free up roughly $20–$40 a month."
        ),
        "first_step": "Pick one easy meal at home this week.",
        "estimated_monthly_savings_low": 20,
        "estimated_monthly_savings_high": 40,
        "effort": "low",
    }
    body.update(overrides)
    return body


def _draft(*suggestions: dict[str, Any], encouragement: str = "Encouragement.") -> AdviceDraft:
    return AdviceDraft.model_validate(
        {"encouragement": encouragement, "suggestions": list(suggestions)}
    )


def test_protected_keywords_use_word_boundaries() -> None:
    assert contains_protected_keyword("Reduce your rent") is True
    assert contains_protected_keyword("A different approach") is False
    assert contains_protected_keyword("Tax time") is True
    assert contains_protected_keyword("Take a taxi") is False


def test_banned_phrases_and_contact_detection() -> None:
    assert contains_banned_phrase("You're wasting money") is True
    assert contains_banned_phrase("You should cut back") is True
    assert contains_banned_phrase("One small swap could free up room") is False
    assert contains_url_or_contact("Visit https://example.com") is True
    assert contains_url_or_contact("Email me at person@example.com") is True
    assert contains_url_or_contact("Call 555-123-4567") is True
    assert contains_url_or_contact("<b>bold</b>") is True
    assert contains_url_or_contact("Roughly $20–$40 a month") is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"category_key": "rent"},
        {"message": "If you'd like, review your rent payment."},
        {"message": "You should stop buying coffee."},
        {"message": "Visit https://example.com for deals."},
        {"message": "Contact person@example.com for help."},
        {"title": "x" * 61},
        {"message": "x" * 281},
        {"first_step": "x" * 141},
        {"estimated_monthly_savings_high": 4.9, "estimated_monthly_savings_low": 1},
        {"estimated_monthly_savings_low": -5, "estimated_monthly_savings_high": 20},
    ],
)
def test_invalid_suggestions_are_dropped(overrides: dict[str, Any]) -> None:
    result = validate_advice(_draft(_suggestion(**overrides)), _payload())
    if overrides.get("estimated_monthly_savings_low") == -5:
        # Negative savings are clamped to 0, not dropped.
        assert result.advice.suggestions[0].estimated_monthly_savings.low == 0
    else:
        assert result.advice.suggestions == []


def test_duplicate_categories_are_dropped_and_ids_are_renumbered() -> None:
    draft = _draft(
        _suggestion(category_key="dining"),
        _suggestion(category_key="dining", title="Second dining idea"),
        _suggestion(category_key="coffee", title="Coffee idea"),
    )
    result = validate_advice(draft, _payload())
    assert [(s.id, s.category_key) for s in result.advice.suggestions] == [
        ("s1", "dining"),
        ("s2", "coffee"),
    ]
    assert result.dropped_count == 1


def test_at_most_three_suggestions_are_kept() -> None:
    draft = _draft(
        _suggestion(category_key="dining"),
        _suggestion(category_key="coffee"),
        _suggestion(category_key="dining", title="Duplicate"),
        _suggestion(category_key="coffee", title="Fourth"),
    )
    result = validate_advice(draft, _payload())
    assert len(result.advice.suggestions) <= 3
    assert len(draft.suggestions) == 4


def test_encouragement_is_truncated_to_240_characters() -> None:
    result = validate_advice(_draft(_suggestion(), encouragement="x" * 300), _payload())
    assert len(result.advice.encouragement) == 240


async def test_service_timeout_falls_back_without_hanging() -> None:
    user = LocalUser(id=uuid.uuid4(), auth0_sub="auth0|slow", created_at=FIXED_NOW)
    store = InMemorySpendingStore()
    seed_advice_fixtures(store, user.id)

    class HangingModel(FakeAdviceModel):
        async def generate(self, system_prompt: str, user_prompt: str) -> str:
            self.calls.append((system_prompt, user_prompt))
            await asyncio.Event().wait()
            return json.dumps({"encouragement": "x", "suggestions": []})

    service = AdviceService(
        advice_store=InMemoryAdviceStore(),
        spending_store=store,
        spending_service=FakeRecurringSpendingService(),
        model=HangingModel(),
        now=lambda: FIXED_NOW,
        rate_limit_enabled=False,
        timeout_seconds=0.05,
    )

    response = await service.generate(user)

    assert response.encouragement == FALLBACK_ENCOURAGEMENT
    assert response.suggestions == []


async def test_tight_budget_response_and_no_model_call() -> None:
    user = LocalUser(id=uuid.uuid4(), auth0_sub="auth0|tight", created_at=FIXED_NOW)
    store = InMemorySpendingStore()
    for month in (
        date(2026, 9, 1),
        date(2026, 10, 1),
        date(2026, 11, 1),
    ):
        store.rows.append(make_snapshot(user.id, month, "dining", "10.00"))
    model = FakeAdviceModel([LLMError("should not be called")])
    service = AdviceService(
        advice_store=InMemoryAdviceStore(),
        spending_store=store,
        spending_service=FakeRecurringSpendingService(),
        model=model,
        now=lambda: FIXED_NOW,
        rate_limit_enabled=False,
    )
    response = await service.generate(user)
    assert response.encouragement == SUPPORTIVE_TIGHT_BUDGET
    assert model.calls == []

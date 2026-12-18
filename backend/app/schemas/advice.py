"""Schemas for the AI advice payload, model output, validator, and API.

The AI payload models use ``extra="forbid"`` so that no unexpected field can
silently enter a model request. API response models contain validated advice
only; deals are attached by the backend after validation.
"""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

DISCLAIMER = "General information only, not financial advice."


class AdvicePayloadPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_months: list[str]
    current_month_to_date: str


class AdvicePayloadCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    monthly_average: float
    current_month_to_date: float


class AdvicePayloadRecurringBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_type: str
    label: str
    count: int
    monthly_total: float


class AdvicePayload(BaseModel):
    """The only data shape ever sent to the advice model."""

    model_config = ConfigDict(extra="forbid")

    currency: Literal["USD"] = "USD"
    period: AdvicePayloadPeriod
    eligible_flexible_monthly_average: float
    categories: list[AdvicePayloadCategory]
    recurring_buckets: list[AdvicePayloadRecurringBucket]

    @property
    def category_keys(self) -> set[str]:
        return {category.key for category in self.categories}

    @property
    def category_averages(self) -> dict[str, float]:
        return {category.key: category.monthly_average for category in self.categories}


class AdviceDraftSuggestion(BaseModel):
    """Unvalidated suggestion shape requested from the model."""

    model_config = ConfigDict(extra="forbid")

    category_key: str
    title: str
    message: str
    first_step: str
    estimated_monthly_savings_low: float
    estimated_monthly_savings_high: float
    effort: Literal["low", "medium"]


class AdviceDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    encouragement: str
    suggestions: list[AdviceDraftSuggestion] = Field(default_factory=list)


class SavingsRange(BaseModel):
    low: int
    high: int
    currency: Literal["USD"] = "USD"


class AdviceDeal(BaseModel):
    """Deal attached after advice validation (populated by the deals pipeline)."""

    title: str
    kind: Literal[
        "coupon",
        "rewards_program",
        "savings_card",
        "store_brand",
        "deal_day",
        "advice",
    ]
    provider: str
    summary: str | None = None
    url: str
    terms_url: str | None = None
    source_url: str | None = None
    expires_at: date | None = None
    retrieved_at: date
    disclosure: str


class AdviceSuggestion(BaseModel):
    id: str
    category_key: str
    title: str
    message: str
    first_step: str
    estimated_monthly_savings: SavingsRange
    effort: Literal["low", "medium"]
    deals: list[AdviceDeal] = Field(default_factory=list)


class StoredAdvice(BaseModel):
    """The validated advice persisted in ``advice_runs.output_json``."""

    encouragement: str
    suggestions: list[AdviceSuggestion] = Field(default_factory=list)


class AdvicePeriod(BaseModel):
    start: date
    end: date


class AdviceResponse(BaseModel):
    advice_id: UUID
    created_at: datetime
    period: AdvicePeriod
    encouragement: str
    suggestions: list[AdviceSuggestion]
    disclaimer: str = DISCLAIMER
    stale: bool = False


class AdviceFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggestion_id: str = Field(min_length=1, max_length=64)
    action: Literal["helpful", "not_for_me", "dismiss"]


class AdviceFeedbackResponse(BaseModel):
    status: Literal["recorded"] = "recorded"


class SettingsPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    advice_enabled: bool


class SettingsResponse(BaseModel):
    advice_enabled: bool


def stored_advice_from_output(output_json: dict[str, Any]) -> StoredAdvice:
    return StoredAdvice.model_validate(output_json)

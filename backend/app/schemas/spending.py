"""Request and response schemas for spending summary and recurring endpoints.

Monetary response values are JSON numbers rounded to cents. The response
contains only monthly category aggregates; no transactions or merchant data.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.services.categorization import CategoryBucket


class SpendingPeriod(BaseModel):
    start: date
    end: date
    months: int


class SpendingTotals(BaseModel):
    spending: float
    essentials: float
    flexible: float


class CategorySummary(BaseModel):
    key: str
    label: str
    bucket: CategoryBucket
    monthly_average: float
    protected: bool


class MonthlySpending(BaseModel):
    month: str
    spending: float
    essentials: float
    flexible: float


class SpendingSummaryResponse(BaseModel):
    period: SpendingPeriod
    currency: Literal["USD"] = "USD"
    totals: SpendingTotals
    categories: list[CategorySummary]
    monthly: list[MonthlySpending]
    computed_at: datetime
    stale: bool
    warnings: list[str]


class RecurringService(BaseModel):
    id: str
    merchant: str = Field(max_length=200, repr=False)
    monthly_amount: float
    frequency: str
    category_key: str
    last_charged: date | None
    review_eligible: bool


class RecurringBucket(BaseModel):
    service_type: str
    count: int
    monthly_total: float


class RecurringResponse(BaseModel):
    services: list[RecurringService]
    buckets: list[RecurringBucket]
    note: str

"""Deterministic, fail-closed validation of model-generated advice.

The model is never trusted to enforce protected categories, tone, length, or
savings limits. Every draft passes through this module before persistence or
response construction.
"""

import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.schemas.advice import (
    AdviceDraft,
    AdviceDraftSuggestion,
    AdvicePayload,
    AdviceSuggestion,
    SavingsRange,
    StoredAdvice,
)
from app.services.policy import PROTECTED_KEYWORDS, is_advice_eligible

FALLBACK_ENCOURAGEMENT = (
    "You're covering the essentials, and that's what matters most. I don't have a "
    "confident idea to share right now—no pressure. Check back anytime."
)
FALLBACK_ADVICE = StoredAdvice(encouragement=FALLBACK_ENCOURAGEMENT, suggestions=[])

BANNED_PHRASES: tuple[str, ...] = (
    "waste",
    "wasted",
    "wasting",
    "wasteful",
    "irresponsible",
    "reckless",
    "frivolous",
    "excessive",
    "too much",
    "bad habit",
    "addiction",
    "guilt",
    "shame",
    "shamed",
    "shaming",
    "embarrassing",
    "over budget",
    "overspending",
    "obviously",
    "you should",
    "you need to",
    "you have to",
    "cut back",
    "cut out",
    "stop spending",
    "grow up",
    "everyone else",
    "compared to others",
)

MAX_SUGGESTIONS = 3
MAX_ENCOURAGEMENT_LENGTH = 240
MAX_TITLE_LENGTH = 60
MAX_MESSAGE_LENGTH = 280
MAX_FIRST_STEP_LENGTH = 140
MIN_SAVINGS_HIGH = Decimal("5")
SAVINGS_CAP_FRACTION = Decimal("0.5")
MAX_PHONE_DIGITS = 10

_WORD_BOUNDARY_KEYWORDS = re.compile(
    r"\b(?:" + "|".join(re.escape(term) for term in PROTECTED_KEYWORDS) + r")\b",
    re.IGNORECASE,
)
_BANNED_SUBSTRINGS: tuple[str, ...] = tuple(term.casefold() for term in BANNED_PHRASES)
_URL_PATTERN = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_PATTERN = re.compile(r"(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}\b")
_HTML_TAG_PATTERN = re.compile(r"<[^>]{1,}>")


def contains_protected_keyword(text: str) -> bool:
    return _WORD_BOUNDARY_KEYWORDS.search(text) is not None


def contains_banned_phrase(text: str) -> bool:
    lowered = text.casefold()
    return any(term in lowered for term in _BANNED_SUBSTRINGS)


def contains_url_or_contact(text: str) -> bool:
    return bool(
        _URL_PATTERN.search(text)
        or _EMAIL_PATTERN.search(text)
        or _PHONE_PATTERN.search(text)
        or _HTML_TAG_PATTERN.search(text)
    )


def _round_dollars(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class ValidationResult:
    advice: StoredAdvice
    violations: list[str]
    original_suggestion_count: int
    dropped_count: int

    @property
    def all_dropped(self) -> bool:
        return self.original_suggestion_count > 0 and self.dropped_count >= (
            self.original_suggestion_count
        )


def _validate_suggestion(
    suggestion: AdviceDraftSuggestion,
    *,
    payload: AdvicePayload,
    seen_categories: set[str],
) -> tuple[AdviceSuggestion | None, str | None]:
    category_key = suggestion.category_key
    if category_key not in payload.category_keys:
        return None, "category was not in the provided payload"
    if not is_advice_eligible(category_key):
        return None, "category is not advice-eligible"
    if category_key in seen_categories:
        return None, "duplicate category"

    text = f"{suggestion.title} {suggestion.message} {suggestion.first_step}"
    if contains_protected_keyword(text):
        return None, "mention of a protected category"
    if contains_banned_phrase(text):
        return None, "banned tone phrase"
    if contains_url_or_contact(text):
        return None, "URL, contact information, or markup is not allowed"

    if not suggestion.title.strip() or len(suggestion.title) > MAX_TITLE_LENGTH:
        return None, "title length limit exceeded"
    if not suggestion.message.strip() or len(suggestion.message) > MAX_MESSAGE_LENGTH:
        return None, "message length limit exceeded"
    if not suggestion.first_step.strip() or len(suggestion.first_step) > MAX_FIRST_STEP_LENGTH:
        return None, "first step length limit exceeded"

    low = suggestion.estimated_monthly_savings_low
    high = suggestion.estimated_monthly_savings_high
    if not math.isfinite(low) or not math.isfinite(high):
        return None, "savings must be finite numbers"

    average = Decimal(str(payload.category_averages[category_key]))
    max_high = max(Decimal("0"), average * SAVINGS_CAP_FRACTION)
    high_decimal = min(max(Decimal(str(high)), Decimal("0")), max_high)
    low_decimal = min(max(Decimal(str(low)), Decimal("0")), high_decimal)
    if high_decimal < MIN_SAVINGS_HIGH:
        return None, "estimated savings are too small"
    rounded_high = _round_dollars(high_decimal)
    rounded_low = min(_round_dollars(low_decimal), rounded_high)
    if Decimal(rounded_high) < MIN_SAVINGS_HIGH:
        return None, "estimated savings are too small"
    if rounded_low < 0:
        rounded_low = 0

    return (
        AdviceSuggestion(
            id="",
            category_key=category_key,
            title=suggestion.title.strip(),
            message=suggestion.message.strip(),
            first_step=suggestion.first_step.strip(),
            estimated_monthly_savings=SavingsRange(
                low=rounded_low,
                high=rounded_high,
                currency="USD",
            ),
            effort=suggestion.effort,
            deals=[],
        ),
        None,
    )


def validate_advice(draft: AdviceDraft, payload: AdvicePayload) -> ValidationResult:
    """Validate a parsed model draft, dropping invalid suggestions."""

    valid: list[AdviceSuggestion] = []
    violations: list[str] = []
    seen_categories: set[str] = set()
    dropped = 0

    for suggestion in draft.suggestions[:MAX_SUGGESTIONS]:
        checked, violation = _validate_suggestion(
            suggestion,
            payload=payload,
            seen_categories=seen_categories,
        )
        if checked is None:
            dropped += 1
            if violation is not None:
                violations.append(violation)
            continue
        seen_categories.add(checked.category_key)
        valid.append(checked)

    # Suggestions beyond the max are never considered; count them so a draft
    # with mostly invalid extra entries is still treated as having dropped.
    if len(draft.suggestions) > MAX_SUGGESTIONS:
        dropped += len(draft.suggestions) - MAX_SUGGESTIONS
        violations.append("more than three suggestions were returned")

    numbered: list[AdviceSuggestion] = []
    for index, valid_suggestion in enumerate(valid[:MAX_SUGGESTIONS], start=1):
        numbered.append(valid_suggestion.model_copy(update={"id": f"s{index}"}))

    encouragement = draft.encouragement.strip()[:MAX_ENCOURAGEMENT_LENGTH]
    if not encouragement:
        encouragement = FALLBACK_ENCOURAGEMENT

    return ValidationResult(
        advice=StoredAdvice(encouragement=encouragement, suggestions=numbered),
        violations=list(dict.fromkeys(violations)),
        original_suggestion_count=len(draft.suggestions),
        dropped_count=dropped,
    )

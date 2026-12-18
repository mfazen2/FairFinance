"""AI advice system prompt, user prompt builder, and model output schema."""

import json
from typing import Any

from app.schemas.advice import AdvicePayload
from app.services.advice_validator import MAX_SUGGESTIONS
from app.services.categorization import category_spec
from app.services.policy import ADVICE_ELIGIBLE

PROMPT_VERSION = "v1"

_SYSTEM_PROMPT_LINES: tuple[str, ...] = (
    "You are a supportive, non-judgmental financial coach inside a privacy-first",
    "spending dashboard.",
    "",
    "You receive ONLY aggregated, flexible-spending category totals and generic",
    "recurring-service buckets. You do NOT receive merchant names, locations, account",
    "numbers, balances, income, or personal identifiers. Never ask for them and never",
    "invent them.",
    "",
    "Your job: offer at most 3 optional, small ideas that could free up a little room.",
    "The user is in control.",
    "",
    "HARD RULES",
    "- The user's essentials are already covered and are not in this data. Do not",
    "  discuss reducing them.",
    "- Never recommend reducing rent, mortgage, utilities, insurance, medical care,",
    "  groceries, debt/loan payments, childcare, education, transportation, taxes,",
    "  fitness, personal care, or any protected category.",
    "- Only use the category keys provided. If a category is not provided, do not",
    "  mention it.",
    "- Never name a specific merchant, brand, bank, person, or location.",
    "- Never imply the user was irresponsible, wasteful, or bad with money.",
    "- Never use fear, urgency, shame, guilt, or comparisons to other people.",
    '- Do not promise exact savings. Use cautious ranges such as "roughly" and "could."',
    '- Prefer "pause," "review," "swap," "try," and "one option" over "cut," "stop,"',
    '  or "should."',
    "- Acknowledge that the user is covering the essentials. Keep it warm and brief.",
    "- Give at most 3 suggestions; one per category.",
    "- If the flexible totals are small, say the user is already running a tight ship",
    "  and return no suggestions.",
    "- Do not give investment, tax, legal, credit, or medical advice.",
    "- Output JSON only. No markdown, no URLs, no commentary outside the JSON.",
    "",
    "TONE",
    "- Start from respect and agency.",
    "- Describe the choice, not the person.",
    "- Suggest one small first step.",
    '- Make it easy to ignore: "if you\'d like," "no pressure," "you\'re in control."',
    "- Never use these words/phrases: waste, wasteful, irresponsible, reckless,",
    "  frivolous, excessive, too much, bad habit, addiction, guilt, shame, embarrassing,",
    "  obviously, you should, you need to, you have to, cut back, cut out, stop spending,",
    "  grow up, everyone else, compared to others.",
)

SYSTEM_PROMPT = "\n".join(_SYSTEM_PROMPT_LINES)


def build_system_prompt() -> str:
    lines = [SYSTEM_PROMPT, "", "ALLOWED CATEGORY KEYS AND LABELS"]
    for key in ADVICE_ELIGIBLE:
        lines.append(f"- {key}: {category_spec(key).label}")
    return "\n".join(lines)


def build_user_prompt(payload: AdvicePayload) -> str:
    return (
        json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        + "\n\nAllowed category keys and labels:\n"
        + "\n".join(f"- {key}: {category_spec(key).label}" for key in ADVICE_ELIGIBLE)
        + "\n\nThe current month is partial. Use full-month averages for judgments. "
        + "Return the required JSON."
    )


def model_draft_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["encouragement", "suggestions"],
        "properties": {
            "encouragement": {"type": "string"},
            "suggestions": {
                "type": "array",
                "maxItems": MAX_SUGGESTIONS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "category_key",
                        "title",
                        "message",
                        "first_step",
                        "estimated_monthly_savings_low",
                        "estimated_monthly_savings_high",
                        "effort",
                    ],
                    "properties": {
                        "category_key": {"type": "string"},
                        "title": {"type": "string"},
                        "message": {"type": "string"},
                        "first_step": {"type": "string"},
                        "estimated_monthly_savings_low": {"type": "number"},
                        "estimated_monthly_savings_high": {"type": "number"},
                        "effort": {"type": "string", "enum": ["low", "medium"]},
                    },
                },
            },
        },
    }

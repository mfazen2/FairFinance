"""Advice policy constants and protected-category checks.

This module is the source of truth for which Plaid Personal Finance Category
(PFC) v2 detailed codes may be used for advice and which are protected. The
internal category keys produced by ``categorization`` are deliberately not
accepted by the Plaid code matcher.
"""

from types import MappingProxyType

ADVICE_ELIGIBLE: MappingProxyType[str, tuple[str, ...]] = MappingProxyType(
    {
        "dining": (
            "FOOD_AND_DRINK_RESTAURANT",
            "FOOD_AND_DRINK_FAST_FOOD",
        ),
        "coffee": ("FOOD_AND_DRINK_COFFEE",),
        "streaming": (
            "ENTERTAINMENT_TV_AND_MOVIES",
            "ENTERTAINMENT_MUSIC_AND_AUDIO",
        ),
        "gaming": ("ENTERTAINMENT_VIDEO_GAMES",),
        "events": ("ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS",),
        "gifts": ("GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",),
        "sporting_goods": ("GENERAL_MERCHANDISE_SPORTING_GOODS",),
    }
)

PROTECTED_PREFIXES: tuple[str, ...] = (
    "RENT_AND_UTILITIES_",
    "MEDICAL_",
    "LOAN_PAYMENTS_",
    "LOAN_DISBURSEMENTS_",
    "TRANSFER_IN_",
    "TRANSFER_OUT_",
    "INCOME_",
    "BANK_FEES_",
    "GOVERNMENT_AND_NON_PROFIT_",
    "TRANSPORTATION_",
    "HOME_IMPROVEMENT_",
    "TRAVEL_",
    "FOOD_AND_DRINK_GROCERIES",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR",
    "PERSONAL_CARE_",
    "GENERAL_MERCHANDISE_",
    "OTHER_",
    "GENERAL_SERVICES_INSURANCE",
    "GENERAL_SERVICES_CHILDCARE",
    "GENERAL_SERVICES_EDUCATION",
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL",
    "GENERAL_SERVICES_AUTOMOTIVE",
    "GENERAL_SERVICES_STORAGE",
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING",
    "ENTERTAINMENT_CASINOS_AND_GAMBLING",
    "ENTERTAINMENT_OTHER_ENTERTAINMENT",
)

PROTECTED_KEYWORDS: tuple[str, ...] = (
    "rent",
    "mortgage",
    "insurance",
    "utility",
    "utilities",
    "electric",
    "water bill",
    "internet",
    "phone bill",
    "medical",
    "doctor",
    "dentist",
    "pharmacy",
    "childcare",
    "daycare",
    "tuition",
    "student loan",
    "debt",
    "tax",
    "groceries",
    "grocery",
    "gas",
    "transit",
    "parking",
    "toll",
    "gym",
    "fitness",
    "personal care",
    "haircut",
    "laundry",
)

ALL_ALLOWED_PLAID_CODES: frozenset[str] = frozenset(
    code for codes in ADVICE_ELIGIBLE.values() for code in codes
)


def is_advice_eligible(category_key: str) -> bool:
    """Return whether an internal category key may be sent to the AI."""

    return category_key in ADVICE_ELIGIBLE


def is_protected_plaid_code(code: str) -> bool:
    """Return whether a Plaid PFC detailed code must be withheld from advice.

    The explicit allowlist is checked before the broad protected prefixes so
    that the two allowed general-merchandise categories remain eligible. The
    function fails closed for every unknown code.
    """

    if code in ALL_ALLOWED_PLAID_CODES:
        return False
    if any(code.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    return True

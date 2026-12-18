"""Deterministic mapping from banking-supplied categories to display buckets.

Plaid Personal Finance Category (PFC) v2 detailed codes are used first, then
the PFC primary category, then the legacy Plaid category string, and finally
``OTHER_OTHER``. Low/unknown confidence always falls back to ``OTHER_OTHER``.
Internal keys are display groupings only; they are never a user-editable
classifier.
"""

from dataclasses import dataclass
from enum import StrEnum

from app.services.policy import is_advice_eligible


class CategoryBucket(StrEnum):
    essential = "essential"
    flexible = "flexible"
    other = "other"


@dataclass(frozen=True)
class CategorySpec:
    key: str
    label: str
    bucket: CategoryBucket

    @property
    def advice_eligible(self) -> bool:
        return is_advice_eligible(self.key)

    @property
    def protected(self) -> bool:
        return not self.advice_eligible


CATEGORY_SPECS: dict[str, CategorySpec] = {
    # Advice-eligible flexible categories (the only categories sent to AI).
    "dining": CategorySpec("dining", "Dining & takeout", CategoryBucket.flexible),
    "coffee": CategorySpec("coffee", "Coffee shops", CategoryBucket.flexible),
    "streaming": CategorySpec("streaming", "Streaming & music", CategoryBucket.flexible),
    "gaming": CategorySpec("gaming", "Games", CategoryBucket.flexible),
    "events": CategorySpec("events", "Events & attractions", CategoryBucket.flexible),
    "gifts": CategorySpec("gifts", "Gifts & novelties", CategoryBucket.flexible),
    "sporting_goods": CategorySpec("sporting_goods", "Sporting goods", CategoryBucket.flexible),
    # Essentials (protected from advice).
    "groceries": CategorySpec("groceries", "Groceries", CategoryBucket.essential),
    "food_other": CategorySpec("food_other", "Other food & drink", CategoryBucket.essential),
    "rent": CategorySpec("rent", "Rent", CategoryBucket.essential),
    "utilities": CategorySpec("utilities", "Utilities", CategoryBucket.essential),
    "internet": CategorySpec("internet", "Internet & cable", CategoryBucket.essential),
    "phone": CategorySpec("phone", "Phone", CategoryBucket.essential),
    "insurance": CategorySpec("insurance", "Insurance", CategoryBucket.essential),
    "medical": CategorySpec("medical", "Medical care", CategoryBucket.essential),
    "transportation_gas": CategorySpec(
        "transportation_gas", "Gas & fuel", CategoryBucket.essential
    ),
    "public_transit": CategorySpec("public_transit", "Public transit", CategoryBucket.essential),
    "parking": CategorySpec("parking", "Parking", CategoryBucket.essential),
    "tolls": CategorySpec("tolls", "Tolls", CategoryBucket.essential),
    "bikes_scooters": CategorySpec("bikes_scooters", "Bikes & scooters", CategoryBucket.essential),
    "loan_payments": CategorySpec(
        "loan_payments", "Loan & debt payments", CategoryBucket.essential
    ),
    "childcare": CategorySpec("childcare", "Childcare", CategoryBucket.essential),
    "education": CategorySpec("education", "Education", CategoryBucket.essential),
    "taxes": CategorySpec("taxes", "Taxes", CategoryBucket.essential),
    "government": CategorySpec("government", "Government & fees", CategoryBucket.essential),
    "legal_accounting": CategorySpec(
        "legal_accounting", "Legal & accounting", CategoryBucket.essential
    ),
    "automotive": CategorySpec("automotive", "Automotive", CategoryBucket.essential),
    "home_repair": CategorySpec(
        "home_repair", "Home repair & maintenance", CategoryBucket.essential
    ),
    "home_security": CategorySpec("home_security", "Home security", CategoryBucket.essential),
    "storage": CategorySpec("storage", "Storage", CategoryBucket.essential),
    "pet_supplies": CategorySpec("pet_supplies", "Pet supplies", CategoryBucket.essential),
    "office_supplies": CategorySpec("office_supplies", "Office supplies", CategoryBucket.essential),
    "clothing": CategorySpec("clothing", "Clothing", CategoryBucket.essential),
    "books_news": CategorySpec("books_news", "Books & news", CategoryBucket.essential),
    "electronics": CategorySpec("electronics", "Electronics", CategoryBucket.essential),
    "department_stores": CategorySpec(
        "department_stores", "Department stores", CategoryBucket.essential
    ),
    "discount_stores": CategorySpec("discount_stores", "Discount stores", CategoryBucket.essential),
    "superstores": CategorySpec("superstores", "Superstores", CategoryBucket.essential),
    "convenience_stores": CategorySpec(
        "convenience_stores", "Convenience stores", CategoryBucket.essential
    ),
    "online_marketplaces": CategorySpec(
        "online_marketplaces", "Online marketplaces", CategoryBucket.essential
    ),
    "other_general_merchandise": CategorySpec(
        "other_general_merchandise", "Other general merchandise", CategoryBucket.essential
    ),
    "home_furniture": CategorySpec("home_furniture", "Furniture", CategoryBucket.essential),
    "home_hardware": CategorySpec("home_hardware", "Hardware", CategoryBucket.essential),
    "home_other": CategorySpec("home_other", "Other home improvement", CategoryBucket.essential),
    # Flexible but not advice-eligible (protected from advice in the MVP).
    "travel_flights": CategorySpec("travel_flights", "Flights", CategoryBucket.flexible),
    "travel_lodging": CategorySpec("travel_lodging", "Lodging", CategoryBucket.flexible),
    "travel_rental_cars": CategorySpec(
        "travel_rental_cars", "Rental cars", CategoryBucket.flexible
    ),
    "travel_other": CategorySpec("travel_other", "Other travel", CategoryBucket.flexible),
    "entertainment_other": CategorySpec(
        "entertainment_other", "Other entertainment", CategoryBucket.flexible
    ),
    "donations": CategorySpec("donations", "Donations", CategoryBucket.flexible),
    "postage_shipping": CategorySpec(
        "postage_shipping", "Postage & shipping", CategoryBucket.flexible
    ),
    "general_services": CategorySpec("general_services", "Other services", CategoryBucket.flexible),
    "taxis_rideshare": CategorySpec(
        "taxis_rideshare", "Taxis & ride shares", CategoryBucket.flexible
    ),
    "other_transportation": CategorySpec(
        "other_transportation", "Other transportation", CategoryBucket.flexible
    ),
    # Sensitive, fees, or ambiguous categories.
    "alcohol": CategorySpec("alcohol", "Alcohol", CategoryBucket.other),
    "tobacco_vape": CategorySpec("tobacco_vape", "Tobacco & vape", CategoryBucket.other),
    "gambling": CategorySpec("gambling", "Gambling", CategoryBucket.other),
    "bank_fees": CategorySpec("bank_fees", "Bank fees", CategoryBucket.other),
    "personal_care": CategorySpec("personal_care", "Personal care", CategoryBucket.other),
    "fitness": CategorySpec("fitness", "Gym & fitness", CategoryBucket.other),
    "laundry": CategorySpec("laundry", "Laundry & dry cleaning", CategoryBucket.other),
    "other_other": CategorySpec("other_other", "Other", CategoryBucket.other),
}

OTHER_SPEC = CATEGORY_SPECS["other_other"]

DETAILED_TO_KEY: dict[str, str] = {
    # FOOD_AND_DRINK
    "FOOD_AND_DRINK_RESTAURANT": "dining",
    "FOOD_AND_DRINK_FAST_FOOD": "dining",
    "FOOD_AND_DRINK_COFFEE": "coffee",
    "FOOD_AND_DRINK_GROCERIES": "groceries",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "alcohol",
    "FOOD_AND_DRINK_VENDING_MACHINES": "food_other",
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": "food_other",
    # GENERAL_MERCHANDISE
    "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS": "books_news",
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": "clothing",
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": "convenience_stores",
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": "department_stores",
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": "discount_stores",
    "GENERAL_MERCHANDISE_ELECTRONICS": "electronics",
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": "gifts",
    "GENERAL_MERCHANDISE_OFFICE_SUPPLIES_AND_PAPER_GOODS": "office_supplies",
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "online_marketplaces",
    "GENERAL_MERCHANDISE_PET_SUPPLIES": "pet_supplies",
    "GENERAL_MERCHANDISE_SPORTING_GOODS": "sporting_goods",
    "GENERAL_MERCHANDISE_SUPERSTORES": "superstores",
    "GENERAL_MERCHANDISE_TOBACCO_AND_VAPE": "tobacco_vape",
    "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE": "other_general_merchandise",
    # HOME_IMPROVEMENT
    "HOME_IMPROVEMENT_FURNITURE": "home_furniture",
    "HOME_IMPROVEMENT_HARDWARE": "home_hardware",
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": "home_repair",
    "HOME_IMPROVEMENT_SECURITY": "home_security",
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": "home_other",
    # ENTERTAINMENT
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": "gambling",
    "ENTERTAINMENT_MUSIC_AND_AUDIO": "streaming",
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": "events",
    "ENTERTAINMENT_TV_AND_MOVIES": "streaming",
    "ENTERTAINMENT_VIDEO_GAMES": "gaming",
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": "entertainment_other",
    # TRANSPORTATION
    "TRANSPORTATION_BIKES_AND_SCOOTERS": "bikes_scooters",
    "TRANSPORTATION_GAS": "transportation_gas",
    "TRANSPORTATION_PARKING": "parking",
    "TRANSPORTATION_PUBLIC_TRANSIT": "public_transit",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "taxis_rideshare",
    "TRANSPORTATION_TOLLS": "tolls",
    "TRANSPORTATION_OTHER_TRANSPORTATION": "other_transportation",
    # TRAVEL
    "TRAVEL_FLIGHTS": "travel_flights",
    "TRAVEL_LODGING": "travel_lodging",
    "TRAVEL_RENTAL_CARS": "travel_rental_cars",
    "TRAVEL_OTHER_TRAVEL": "travel_other",
    # RENT_AND_UTILITIES
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "utilities",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "internet",
    "RENT_AND_UTILITIES_RENT": "rent",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "utilities",
    "RENT_AND_UTILITIES_TELEPHONE": "phone",
    "RENT_AND_UTILITIES_WATER": "utilities",
    "RENT_AND_UTILITIES_OTHER_UTILITIES": "utilities",
    # LOAN_PAYMENTS (credit card payments are filtered out before aggregation)
    "LOAN_PAYMENTS_CAR_PAYMENT": "loan_payments",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "loan_payments",
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": "loan_payments",
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": "loan_payments",
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "loan_payments",
    "LOAN_PAYMENTS_OTHER_PAYMENT": "loan_payments",
    # BANK_FEES
    "BANK_FEES_ATM_FEES": "bank_fees",
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": "bank_fees",
    "BANK_FEES_INSUFFICIENT_FUNDS": "bank_fees",
    "BANK_FEES_INTEREST_CHARGE": "bank_fees",
    "BANK_FEES_OVERDRAFT_FEES": "bank_fees",
    "BANK_FEES_OTHER_BANK_FEES": "bank_fees",
    # GOVERNMENT_AND_NON_PROFIT
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": "donations",
    "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES": "government",
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "taxes",
    "GOVERNMENT_AND_NON_PROFIT_OTHER_GOVERNMENT_AND_NON_PROFIT": "government",
    # MEDICAL
    "MEDICAL_DENTAL_CARE": "medical",
    "MEDICAL_EYE_CARE": "medical",
    "MEDICAL_NURSING_CARE": "medical",
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": "medical",
    "MEDICAL_PRIMARY_CARE": "medical",
    "MEDICAL_VETERINARY_SERVICES": "medical",
    "MEDICAL_OTHER_MEDICAL": "medical",
    # PERSONAL_CARE
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "fitness",
    "PERSONAL_CARE_HAIR_AND_BEAUTY": "personal_care",
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": "laundry",
    "PERSONAL_CARE_OTHER_PERSONAL_CARE": "personal_care",
    # GENERAL_SERVICES
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING": "legal_accounting",
    "GENERAL_SERVICES_AUTOMOTIVE": "automotive",
    "GENERAL_SERVICES_CHILDCARE": "childcare",
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL": "legal_accounting",
    "GENERAL_SERVICES_EDUCATION": "education",
    "GENERAL_SERVICES_INSURANCE": "insurance",
    "GENERAL_SERVICES_POSTAGE_AND_SHIPPING": "postage_shipping",
    "GENERAL_SERVICES_STORAGE": "storage",
    "GENERAL_SERVICES_OTHER_GENERAL_SERVICES": "general_services",
    # OTHER
    "OTHER_OTHER": "other_other",
}

PRIMARY_TO_KEY: dict[str, str] = {
    "FOOD_AND_DRINK": "food_other",
    "GENERAL_MERCHANDISE": "other_general_merchandise",
    "HOME_IMPROVEMENT": "home_other",
    "ENTERTAINMENT": "entertainment_other",
    "TRANSPORTATION": "other_transportation",
    "TRAVEL": "travel_other",
    "RENT_AND_UTILITIES": "utilities",
    "LOAN_PAYMENTS": "loan_payments",
    "BANK_FEES": "bank_fees",
    "GOVERNMENT_AND_NON_PROFIT": "government",
    "MEDICAL": "medical",
    "PERSONAL_CARE": "personal_care",
    "GENERAL_SERVICES": "general_services",
    "OTHER": "other_other",
}

LEGACY_CATEGORY_TO_KEY: dict[str, str] = {
    "food and drink": "food_other",
    "groceries": "groceries",
    "supermarkets and groceries": "groceries",
    "grocery stores": "groceries",
    "restaurant": "dining",
    "restaurants": "dining",
    "fast food": "dining",
    "coffee shop": "coffee",
    "coffee shops": "coffee",
    "bars": "alcohol",
    "nightlife": "alcohol",
    "shops": "other_general_merchandise",
    "shopping": "other_general_merchandise",
    "clothing and accessories": "clothing",
    "electronics": "electronics",
    "travel": "travel_other",
    "recreation": "entertainment_other",
    "arts and entertainment": "entertainment_other",
    "healthcare": "medical",
    "medical": "medical",
    "drug stores and pharmacies": "medical",
    "doctors and dentists": "medical",
    "hospitals": "medical",
    "service": "general_services",
    "services": "general_services",
    "community": "government",
    "government and non-profit": "government",
    "bank fees": "bank_fees",
    "tax": "taxes",
    "utilities": "utilities",
    "rent": "rent",
    "payment": "loan_payments",
    "loan payments": "loan_payments",
    "gas stations": "transportation_gas",
    "public transit": "public_transit",
    "parking": "parking",
    "tolls": "tolls",
    "pharmacy": "medical",
    "gyms and fitness centers": "fitness",
    "personal care": "personal_care",
}

EXCLUDED_DETAILED_PREFIXES: tuple[str, ...] = (
    "INCOME_",
    "TRANSFER_IN_",
    "TRANSFER_OUT_",
    "LOAN_DISBURSEMENTS_",
)
EXCLUDED_DETAILED_CODES: frozenset[str] = frozenset({"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"})
EXCLUDED_PRIMARY_CODES: frozenset[str] = frozenset(
    {"INCOME", "TRANSFER_IN", "TRANSFER_OUT", "LOAN_DISBURSEMENTS"}
)
EXCLUDED_LEGACY_CATEGORIES: frozenset[str] = frozenset(
    {
        "income",
        "transfer",
        "payroll",
        "loan disbursements",
        "credit card payment",
    }
)
LOW_CONFIDENCE_LEVELS: frozenset[str] = frozenset({"LOW", "UNKNOWN"})


def _normalize_legacy(value: str) -> str:
    return " ".join(value.lower().replace("&", "and").split())


def is_excluded_transaction(
    *,
    pfc_detailed: str | None,
    pfc_primary: str | None,
    legacy_category: str | None,
) -> bool:
    """Return whether a transaction must be left out of spending totals."""

    detailed = pfc_detailed or ""
    primary = pfc_primary or ""
    if detailed in EXCLUDED_DETAILED_CODES or detailed.startswith(EXCLUDED_DETAILED_PREFIXES):
        return True
    if primary in EXCLUDED_PRIMARY_CODES:
        return True
    if not detailed and not primary and legacy_category:
        return _normalize_legacy(legacy_category) in EXCLUDED_LEGACY_CATEGORIES
    return False


def categorize_fields(
    *,
    pfc_detailed: str | None,
    pfc_primary: str | None,
    legacy_category: str | None = None,
    confidence: str | None = None,
) -> CategorySpec:
    """Map banking categories to an internal display category."""

    if confidence is not None and confidence.upper() in LOW_CONFIDENCE_LEVELS:
        return OTHER_SPEC
    if pfc_detailed:
        key = DETAILED_TO_KEY.get(pfc_detailed)
        if key is not None:
            return CATEGORY_SPECS[key]
    if pfc_primary:
        key = PRIMARY_TO_KEY.get(pfc_primary)
        if key is not None:
            return CATEGORY_SPECS[key]
    if legacy_category:
        key = LEGACY_CATEGORY_TO_KEY.get(_normalize_legacy(legacy_category))
        if key is not None:
            return CATEGORY_SPECS[key]
    return OTHER_SPEC


def category_spec(key: str) -> CategorySpec:
    """Return the spec for an internal key, defaulting to ``other_other``."""

    return CATEGORY_SPECS.get(key, OTHER_SPEC)

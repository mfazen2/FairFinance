import pytest
from app.services.categorization import (
    CATEGORY_SPECS,
    DETAILED_TO_KEY,
    LEGACY_CATEGORY_TO_KEY,
    PRIMARY_TO_KEY,
    CategoryBucket,
    categorize_fields,
    category_spec,
    is_excluded_transaction,
)
from app.services.policy import (
    ADVICE_ELIGIBLE,
    ALL_ALLOWED_PLAID_CODES,
    PROTECTED_KEYWORDS,
    PROTECTED_PREFIXES,
    is_advice_eligible,
    is_protected_plaid_code,
)

EXPECTED_ADVICE_KEYS = {
    "dining",
    "coffee",
    "streaming",
    "gaming",
    "events",
    "gifts",
    "sporting_goods",
}
EXPECTED_ADVICE_LABELS = {
    "dining": "Dining & takeout",
    "coffee": "Coffee shops",
    "streaming": "Streaming & music",
    "gaming": "Games",
    "events": "Events & attractions",
    "gifts": "Gifts & novelties",
    "sporting_goods": "Sporting goods",
}


def test_advice_allowlist_is_exact_and_fails_closed() -> None:
    assert set(ADVICE_ELIGIBLE) == EXPECTED_ADVICE_KEYS
    for key, codes in ADVICE_ELIGIBLE.items():
        assert is_advice_eligible(key)
        spec = category_spec(key)
        assert spec.label == EXPECTED_ADVICE_LABELS[key]
        assert spec.bucket == CategoryBucket.flexible
        assert spec.advice_eligible is True
        assert spec.protected is False
        for code in codes:
            assert code in ALL_ALLOWED_PLAID_CODES
            assert is_protected_plaid_code(code) is False

    for key in ("groceries", "rent", "medical", "travel_flights", "bank_fees", "other_other"):
        assert not is_advice_eligible(key)
        assert category_spec(key).protected is True
    # Internal keys are never valid Plaid codes.
    assert is_protected_plaid_code("dining") is True
    assert is_protected_plaid_code("") is True
    assert is_protected_plaid_code("SOMETHING_UNKNOWN") is True


def test_general_merchandise_protection_allows_only_gifts_and_sporting_goods() -> None:
    allowed = {
        "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",
        "GENERAL_MERCHANDISE_SPORTING_GOODS",
    }
    gm_codes = {code for code in DETAILED_TO_KEY if code.startswith("GENERAL_MERCHANDISE_")}
    assert allowed <= gm_codes
    for code in gm_codes:
        assert is_protected_plaid_code(code) is (code not in allowed)

    for prefix in PROTECTED_PREFIXES:
        assert is_protected_plaid_code(prefix + "SOMETHING") is True
    assert "rent" in PROTECTED_KEYWORDS
    assert "groceries" in PROTECTED_KEYWORDS


def test_all_mapped_keys_exist_and_non_eligible_categories_are_protected() -> None:
    mapped_keys = (
        set(DETAILED_TO_KEY.values())
        | set(PRIMARY_TO_KEY.values())
        | set(LEGACY_CATEGORY_TO_KEY.values())
    )
    assert mapped_keys <= set(CATEGORY_SPECS)
    for key, spec in CATEGORY_SPECS.items():
        assert spec.key == key
        assert spec.label
        if key not in EXPECTED_ADVICE_KEYS:
            assert spec.protected is True
            assert spec.bucket in (
                CategoryBucket.essential,
                CategoryBucket.flexible,
                CategoryBucket.other,
            )
        if spec.bucket == CategoryBucket.other:
            assert spec.protected is True


def test_pfc_v2_detailed_takes_precedence() -> None:
    spec = categorize_fields(
        pfc_detailed="FOOD_AND_DRINK_COFFEE",
        pfc_primary="FOOD_AND_DRINK",
        legacy_category="Restaurants",
        confidence="HIGH",
    )

    assert spec.key == "coffee"


def test_pfc_v2_unknown_detailed_falls_back_to_primary_then_legacy() -> None:
    primary_spec = categorize_fields(
        pfc_detailed="FOOD_AND_DRINK_RESTAURANTS_V1",
        pfc_primary="FOOD_AND_DRINK",
        legacy_category="Restaurants",
        confidence="MEDIUM",
    )
    assert primary_spec.key == "food_other"

    # PFC v1-style primary-only payload.
    v1_spec = categorize_fields(
        pfc_detailed=None,
        pfc_primary="RENT_AND_UTILITIES",
        confidence=None,
    )
    assert v1_spec.key == "utilities"

    legacy_spec = categorize_fields(
        pfc_detailed="UNKNOWN_DETAILED",
        pfc_primary=None,
        legacy_category="Restaurants",
        confidence="HIGH",
    )
    assert legacy_spec.key == "dining"

    legacy_only = categorize_fields(
        pfc_detailed=None,
        pfc_primary=None,
        legacy_category="Gyms & Fitness Centers",
    )
    assert legacy_only.key == "fitness"

    fallback = categorize_fields(
        pfc_detailed="UNKNOWN_DETAILED",
        pfc_primary="UNKNOWN_PRIMARY",
        legacy_category="Unknown legacy",
        confidence="HIGH",
    )
    assert fallback.key == "other_other"
    assert fallback.bucket == CategoryBucket.other
    assert fallback.protected is True


@pytest.mark.parametrize("confidence", ["LOW", "UNKNOWN", "low", "unknown"])
def test_low_or_unknown_confidence_maps_to_other_other(confidence: str) -> None:
    spec = categorize_fields(
        pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
        pfc_primary="FOOD_AND_DRINK",
        legacy_category="Restaurants",
        confidence=confidence,
    )

    assert spec.key == "other_other"


@pytest.mark.parametrize("confidence", ["HIGH", "MEDIUM", None])
def test_high_medium_and_missing_confidence_use_category(confidence: str | None) -> None:
    spec = categorize_fields(
        pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
        pfc_primary="FOOD_AND_DRINK",
        confidence=confidence,
    )

    assert spec.key == "dining"


def test_unknown_category_key_defaults_to_other_other() -> None:
    assert category_spec("does_not_exist").key == "other_other"


@pytest.mark.parametrize(
    ("detailed", "primary", "legacy"),
    [
        ("INCOME_WAGES", "INCOME", None),
        ("INCOME_OTHER_INCOME", None, None),
        (None, "INCOME", None),
        ("TRANSFER_IN_ACCOUNT_TRANSFER", None, None),
        ("TRANSFER_OUT_ACCOUNT_TRANSFER", None, None),
        (None, "TRANSFER_IN", None),
        (None, "TRANSFER_OUT", None),
        ("LOAN_DISBURSEMENTS_LOAN_DISBURSEMENT", None, None),
        (None, "LOAN_DISBURSEMENTS", None),
        ("LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", None, None),
        (None, None, "Income"),
        (None, None, "Transfer"),
        (None, None, "Payroll"),
        (None, None, "Loan Disbursements"),
        (None, None, "Credit Card Payment"),
    ],
)
def test_excluded_transactions(
    detailed: str | None, primary: str | None, legacy: str | None
) -> None:
    assert is_excluded_transaction(
        pfc_detailed=detailed,
        pfc_primary=primary,
        legacy_category=legacy,
    )


@pytest.mark.parametrize(
    ("detailed", "primary", "legacy"),
    [
        ("FOOD_AND_DRINK_RESTAURANT", "FOOD_AND_DRINK", None),
        ("LOAN_PAYMENTS_CAR_PAYMENT", "LOAN_PAYMENTS", None),
        ("LOAN_PAYMENTS_MORTGAGE_PAYMENT", None, None),
        (None, "LOAN_PAYMENTS", None),
        (None, None, "Restaurants"),
        ("FOOD_AND_DRINK_RESTAURANT", "FOOD_AND_DRINK", "Transfer"),
    ],
)
def test_non_excluded_transactions_are_kept(
    detailed: str | None, primary: str | None, legacy: str | None
) -> None:
    assert not is_excluded_transaction(
        pfc_detailed=detailed,
        pfc_primary=primary,
        legacy_category=legacy,
    )

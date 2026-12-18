from datetime import date
from decimal import Decimal

import pytest
from app.services.plaid_sdk import SpendTxn
from app.services.spending_service import aggregate_spend_txns

from tests.spending_helpers import make_txn

TODAY = date(2026, 12, 17)


def _fixture_transactions() -> list[SpendTxn]:
    return [
        # December activity.
        make_txn(
            "t1",
            amount="25.50",
            tx_date=date(2026, 12, 5),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
        ),
        make_txn(
            "t3",
            amount="-5.50",
            tx_date=date(2026, 12, 8),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
        ),
        make_txn(
            "t4",
            amount="6.25",
            tx_date=date(2026, 12, 6),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_COFFEE",
        ),
        make_txn(
            "t6",
            amount="1500.00",
            tx_date=date(2026, 12, 1),
            pfc_primary="RENT_AND_UTILITIES",
            pfc_detailed="RENT_AND_UTILITIES_RENT",
        ),
        make_txn(
            "t10",
            amount="5.00",
            tx_date=date(2026, 12, 3),
            pfc_primary="GENERAL_MERCHANDISE",
            pfc_detailed="GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",
        ),
        make_txn(
            "t11",
            amount="-20.00",
            tx_date=date(2026, 12, 4),
            pfc_primary="GENERAL_MERCHANDISE",
            pfc_detailed="GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",
        ),
        make_txn(
            "keep-loan",
            amount="250.00",
            tx_date=date(2026, 12, 2),
            pfc_primary="LOAN_PAYMENTS",
            pfc_detailed="LOAN_PAYMENTS_CAR_PAYMENT",
        ),
        make_txn(
            "lc1",
            amount="40.00",
            tx_date=date(2026, 12, 7),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
            confidence="LOW",
        ),
        make_txn(
            "t22",
            amount="18.00",
            tx_date=date(2026, 12, 9),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR",
        ),
        make_txn(
            "legacy1",
            amount="9.00",
            tx_date=date(2026, 12, 10),
            pfc_primary=None,
            pfc_detailed=None,
            confidence=None,
            legacy_category="Restaurants",
        ),
        make_txn(
            "v1",
            amount="4.50",
            tx_date=date(2026, 12, 11),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_RESTAURANTS_V1",
        ),
        make_txn(
            "t25",
            amount="10.00",
            tx_date=date(2026, 12, 12),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_GROCERIES",
            confidence="UNKNOWN",
        ),
        make_txn(
            "t26",
            amount="3.00",
            tx_date=date(2026, 12, 13),
            pfc_primary=None,
            pfc_detailed=None,
            confidence=None,
        ),
        # November activity.
        make_txn(
            "t2",
            amount="10.00",
            tx_date=date(2026, 11, 10),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_FAST_FOOD",
        ),
        make_txn(
            "t5",
            amount="120.00",
            tx_date=date(2026, 11, 15),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_GROCERIES",
        ),
        make_txn(
            "t7",
            amount="15.49",
            tx_date=date(2026, 11, 20),
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_TV_AND_MOVIES",
        ),
        # October activity (duplicated across two items).
        make_txn(
            "dedupe",
            amount="12.00",
            tx_date=date(2026, 10, 2),
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_VIDEO_GAMES",
        ),
        make_txn(
            "dedupe",
            amount="12.00",
            tx_date=date(2026, 10, 2),
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_VIDEO_GAMES",
        ),
        # Window boundary transactions.
        make_txn(
            "b1",
            amount="7.00",
            tx_date=date(2026, 6, 20),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_GROCERIES",
        ),
        make_txn(
            "x6",
            amount="40.00",
            tx_date=date(2026, 6, 19),
            pfc_primary="FOOD_AND_DRINK",
            pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
        ),
        # Excluded: pending.
        make_txn(
            "p1",
            amount="99.00",
            tx_date=date(2026, 12, 5),
            pending=True,
        ),
        # Excluded: transfers, card payment, income, loan disbursement.
        make_txn(
            "x1",
            amount="500.00",
            tx_date=date(2026, 12, 5),
            pfc_primary="TRANSFER_OUT",
            pfc_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER",
        ),
        make_txn(
            "x2",
            amount="300.00",
            tx_date=date(2026, 12, 5),
            pfc_primary="LOAN_PAYMENTS",
            pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
        ),
        make_txn(
            "x3",
            amount="2000.00",
            tx_date=date(2026, 12, 5),
            pfc_primary="INCOME",
            pfc_detailed="INCOME_WAGES",
        ),
        make_txn(
            "x4",
            amount="1000.00",
            tx_date=date(2026, 12, 5),
            pfc_primary="LOAN_DISBURSEMENTS",
            pfc_detailed="LOAN_DISBURSEMENTS_LOAN_DISBURSEMENT",
        ),
        # Excluded: non-USD.
        make_txn(
            "x5",
            amount="30.00",
            tx_date=date(2026, 12, 5),
            currency="EUR",
        ),
    ]


def test_fixture_transactions_match_expected_monthly_category_totals() -> None:
    result = aggregate_spend_txns(_fixture_transactions(), today=TODAY)

    expected = {
        (date(2026, 6, 1), "groceries"): Decimal("7.00"),
        (date(2026, 10, 1), "gaming"): Decimal("12.00"),
        (date(2026, 11, 1), "dining"): Decimal("10.00"),
        (date(2026, 11, 1), "groceries"): Decimal("120.00"),
        (date(2026, 11, 1), "streaming"): Decimal("15.49"),
        (date(2026, 12, 1), "alcohol"): Decimal("18.00"),
        (date(2026, 12, 1), "coffee"): Decimal("6.25"),
        (date(2026, 12, 1), "dining"): Decimal("29.00"),
        (date(2026, 12, 1), "food_other"): Decimal("4.50"),
        (date(2026, 12, 1), "gifts"): Decimal("0.00"),
        (date(2026, 12, 1), "loan_payments"): Decimal("250.00"),
        (date(2026, 12, 1), "other_other"): Decimal("53.00"),
        (date(2026, 12, 1), "rent"): Decimal("1500.00"),
    }
    assert result.monthly_totals == expected
    assert result.has_non_usd is True


def test_pending_transactions_are_excluded() -> None:
    result = aggregate_spend_txns(
        [make_txn("pending", amount="50.00", pending=True), make_txn("posted", amount="10.00")],
        today=TODAY,
    )

    assert result.monthly_totals == {(date(2026, 12, 1), "dining"): Decimal("10.00")}


@pytest.mark.parametrize(
    ("primary", "detailed"),
    [
        ("INCOME", "INCOME_WAGES"),
        ("TRANSFER_IN", "TRANSFER_IN_ACCOUNT_TRANSFER"),
        ("TRANSFER_OUT", "TRANSFER_OUT_ACCOUNT_TRANSFER"),
        ("LOAN_DISBURSEMENTS", "LOAN_DISBURSEMENTS_LOAN_DISBURSEMENT"),
        ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
    ],
)
def test_excluded_categories_are_not_aggregated(primary: str, detailed: str) -> None:
    result = aggregate_spend_txns(
        [
            make_txn(
                "excluded",
                amount="300.00",
                pfc_primary=primary,
                pfc_detailed=detailed,
            )
        ],
        today=TODAY,
    )

    assert result.monthly_totals == {}


def test_other_loan_payments_are_kept_as_essential_spending() -> None:
    result = aggregate_spend_txns(
        [
            make_txn(
                "car",
                amount="250.00",
                pfc_primary="LOAN_PAYMENTS",
                pfc_detailed="LOAN_PAYMENTS_CAR_PAYMENT",
            )
        ],
        today=TODAY,
    )

    assert result.monthly_totals == {(date(2026, 12, 1), "loan_payments"): Decimal("250.00")}


def test_refunds_net_against_category_and_clamp_at_zero() -> None:
    txns = [
        make_txn("a", amount="25.00", pfc_detailed="FOOD_AND_DRINK_RESTAURANT"),
        make_txn("b", amount="-5.50", pfc_detailed="FOOD_AND_DRINK_RESTAURANT"),
        make_txn(
            "c",
            amount="5.00",
            pfc_primary="GENERAL_MERCHANDISE",
            pfc_detailed="GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",
        ),
        make_txn(
            "d",
            amount="-20.00",
            pfc_primary="GENERAL_MERCHANDISE",
            pfc_detailed="GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES",
        ),
        make_txn(
            "e",
            amount="15.49",
            pfc_primary="ENTERTAINMENT",
            pfc_detailed="ENTERTAINMENT_TV_AND_MOVIES",
        ),
    ]

    result = aggregate_spend_txns(txns, today=TODAY)

    assert result.monthly_totals[(date(2026, 12, 1), "dining")] == Decimal("19.50")
    assert result.monthly_totals[(date(2026, 12, 1), "gifts")] == Decimal("0.00")
    assert result.monthly_totals[(date(2026, 12, 1), "streaming")] == Decimal("15.49")


def test_duplicate_transaction_ids_across_items_are_counted_once() -> None:
    txns = [
        make_txn("shared-id", amount="30.00"),
        make_txn("shared-id", amount="30.00"),
        make_txn("other-id", amount="5.00"),
    ]

    result = aggregate_spend_txns(txns, today=TODAY)

    assert result.monthly_totals == {(date(2026, 12, 1), "dining"): Decimal("35.00")}


@pytest.mark.parametrize("currency", ["EUR", "CAD", None])
def test_non_usd_transactions_are_excluded_and_flagged(currency: str | None) -> None:
    result = aggregate_spend_txns(
        [make_txn("foreign", amount="20.00", currency=currency)],
        today=TODAY,
    )

    assert result.monthly_totals == {}
    assert result.has_non_usd is True


def test_window_boundary_is_inclusive_and_future_dates_excluded() -> None:
    txns = [
        make_txn("before", amount="10.00", tx_date=date(2026, 6, 19)),
        make_txn("boundary", amount="7.00", tx_date=date(2026, 6, 20)),
        make_txn("today", amount="3.00", tx_date=date(2026, 12, 17)),
        make_txn("future", amount="40.00", tx_date=date(2026, 12, 18)),
    ]

    result = aggregate_spend_txns(txns, today=TODAY)

    assert result.monthly_totals == {
        (date(2026, 6, 1), "dining"): Decimal("7.00"),
        (date(2026, 12, 1), "dining"): Decimal("3.00"),
    }


def test_amounts_use_decimal_arithmetic_and_round_to_cents() -> None:
    result = aggregate_spend_txns(
        [
            make_txn("a", amount="0.10"),
            make_txn("b", amount="0.20"),
            make_txn("c", amount="10.005"),
        ],
        today=TODAY,
    )

    assert result.monthly_totals[(date(2026, 12, 1), "dining")] == Decimal("10.31")

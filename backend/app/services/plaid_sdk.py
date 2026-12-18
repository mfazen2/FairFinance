"""Thin asynchronous wrapper around the synchronous Plaid Python SDK.

Every outbound Plaid call runs in a worker thread so the event loop is never
blocked. The wrapper returns only the fields the application needs and maps
Plaid failures to safe internal error kinds; Plaid error messages and request
details are never propagated to callers or logs.

The transaction and recurring adapters strip raw Plaid payloads immediately:
merchant names, locations, account IDs, balances, descriptions, and every
other raw field are discarded before anything is returned to the service.
"""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from plaid import ApiClient, ApiException, Configuration, Environment
from plaid.api import plaid_api
from plaid.model.country_code import CountryCode
from plaid.model.institutions_get_by_id_request import InstitutionsGetByIdRequest
from plaid.model.item_get_request import ItemGetRequest
from plaid.model.item_public_token_exchange_request import ItemPublicTokenExchangeRequest
from plaid.model.item_remove_request import ItemRemoveRequest
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_update import LinkTokenCreateRequestUpdate
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.products import Products
from plaid.model.transactions_recurring_get_request import TransactionsRecurringGetRequest
from plaid.model.transactions_recurring_get_request_options import (
    TransactionsRecurringGetRequestOptions,
)
from plaid.model.transactions_refresh_request import TransactionsRefreshRequest
from plaid.model.transactions_sync_request import TransactionsSyncRequest
from plaid.model.transactions_sync_request_options import TransactionsSyncRequestOptions
from plaid.model.webhook_verification_key_get_request import WebhookVerificationKeyGetRequest

PlaidErrorKind = Literal[
    "reauth_required",
    "connection_error",
    "rate_limited",
    "unsupported_currency",
]
LinkMode = Literal["connect", "update"]

TRANSACTIONS_SYNC_COUNT = 500
TRANSACTIONS_SYNC_MAX_PAGES = 50

_PLAID_HOSTS = {
    "sandbox": Environment.Sandbox,
    "development": "https://development.plaid.com",
    "production": Environment.Production,
}

_REAUTH_ERROR_CODES = frozenset(
    {
        "ITEM_LOGIN_REQUIRED",
        "INVALID_CREDENTIALS",
        "INVALID_MFA",
        "ITEM_LOCKED",
        "INVALID_UPDATED_USERNAME",
        "USER_SETUP_REQUIRED",
    }
)
_UNSUPPORTED_CURRENCY_CODES = frozenset({"INVALID_CURRENCY", "UNSUPPORTED_CURRENCY"})


class PlaidGatewayError(Exception):
    """Safe Plaid failure. Never carries Plaid's raw message or request data."""

    def __init__(self, kind: PlaidErrorKind) -> None:
        super().__init__(kind)
        self.kind = kind


class PlaidNotConfiguredError(Exception):
    """Raised when Plaid credentials have not been configured."""


@dataclass(frozen=True)
class LinkTokenResult:
    link_token: str = field(repr=False)
    expiration: datetime | None = None


@dataclass(frozen=True)
class ExchangeResult:
    access_token: str = field(repr=False)
    plaid_item_id: str = field(repr=False)


@dataclass(frozen=True)
class SpendTxn:
    """Minimal transaction projection used only in memory during aggregation."""

    id: str = field(repr=False)
    date: date
    amount: Decimal
    pfc_primary: str | None
    pfc_detailed: str | None
    confidence: str | None
    currency: str | None
    pending: bool
    legacy_category: str | None = None


@dataclass(frozen=True)
class TransactionSyncResult:
    transactions: tuple[SpendTxn, ...]
    truncated: bool = False


@dataclass(frozen=True)
class RecurringStream:
    """Minimal outflow recurring-stream projection. Merchant name is transient."""

    stream_id: str = field(repr=False)
    merchant: str = field(repr=False)
    amount: Decimal
    currency: str | None
    frequency: str
    is_active: bool
    pfc_primary: str | None
    pfc_detailed: str | None
    confidence: str | None
    last_charged: date | None
    legacy_category: str | None = None


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _optional_str(value: Any) -> str | None:
    if isinstance(value, str):
        return value if value else None
    return None


def _model_str(value: Any) -> str | None:
    """Extract a string from plain values or Plaid's ModelSimple enums."""

    if isinstance(value, str):
        return value if value else None
    inner = getattr(value, "value", None)
    if isinstance(inner, str):
        return inner if inner else None
    return None


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float, str)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    return None


def _as_bool(value: Any) -> bool:
    return value if isinstance(value, bool) else False


def _extract_pfc(raw: Any) -> tuple[str | None, str | None, str | None]:
    pfc = _field(raw, "personal_finance_category")
    primary = _optional_str(_field(pfc, "primary"))
    detailed = _optional_str(_field(pfc, "detailed"))
    confidence = _optional_str(_field(pfc, "confidence_level"))
    if confidence is not None:
        confidence = confidence.upper()
    return primary, detailed, confidence


def _extract_legacy_category(raw: Any) -> str | None:
    category = _field(raw, "category")
    if isinstance(category, str):
        return category or None
    if isinstance(category, (list, tuple)):
        values = [item for item in category if isinstance(item, str) and item]
        if values:
            # Plaid's legacy category list is broad-to-specific; keep the most
            # specific label for the deterministic fallback map.
            return values[-1]
    return None


def _extract_spend_txn(raw: Any) -> SpendTxn | None:
    transaction_id = _optional_str(_field(raw, "transaction_id"))
    transaction_date = _as_date(_field(raw, "date"))
    amount = _as_decimal(_field(raw, "amount"))
    if transaction_id is None or transaction_date is None or amount is None:
        return None
    primary, detailed, confidence = _extract_pfc(raw)
    return SpendTxn(
        id=transaction_id,
        date=transaction_date,
        amount=amount,
        pfc_primary=primary,
        pfc_detailed=detailed,
        confidence=confidence,
        currency=_optional_str(_field(raw, "iso_currency_code")),
        pending=_as_bool(_field(raw, "pending")),
        legacy_category=_extract_legacy_category(raw),
    )


def _extract_recurring_stream(raw: Any) -> RecurringStream | None:
    stream_id = _optional_str(_field(raw, "stream_id"))
    if stream_id is None:
        return None
    average = _field(raw, "average_amount")
    amount = _as_decimal(_field(average, "amount"))
    if amount is None:
        return None
    merchant = _optional_str(_field(raw, "merchant_name")) or _optional_str(
        _field(raw, "description")
    )
    if merchant is None:
        merchant = "Unknown"
    frequency = _model_str(_field(raw, "frequency")) or "UNKNOWN"
    primary, detailed, confidence = _extract_pfc(raw)
    return RecurringStream(
        stream_id=stream_id,
        merchant=merchant,
        amount=abs(amount),
        currency=_optional_str(_field(average, "iso_currency_code")),
        frequency=frequency.upper(),
        is_active=_as_bool(_field(raw, "is_active")),
        pfc_primary=primary,
        pfc_detailed=detailed,
        confidence=confidence,
        last_charged=_as_date(_field(raw, "last_date")),
        legacy_category=_extract_legacy_category(raw),
    )


class PlaidGateway(Protocol):
    """Boundary used by connection, webhook, and spending services."""

    async def create_link_token(
        self,
        *,
        client_user_id: str,
        mode: LinkMode,
        access_token: str | None,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
    ) -> LinkTokenResult: ...

    async def exchange_public_token(self, public_token: str) -> ExchangeResult: ...

    async def get_item_institution_id(self, access_token: str) -> str: ...

    async def get_institution_name(self, institution_id: str) -> str: ...

    async def remove_item(self, access_token: str) -> None: ...

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]: ...

    async def sync_transactions(self, access_token: str) -> TransactionSyncResult: ...

    async def refresh_transactions(self, access_token: str) -> None: ...

    async def get_recurring_transactions(
        self, access_token: str
    ) -> tuple[RecurringStream, ...]: ...


class UnavailablePlaidGateway:
    """Fail-closed gateway used when Plaid credentials are absent."""

    async def create_link_token(
        self,
        *,
        client_user_id: str,
        mode: LinkMode,
        access_token: str | None,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
    ) -> LinkTokenResult:
        raise PlaidNotConfiguredError

    async def exchange_public_token(self, public_token: str) -> ExchangeResult:
        raise PlaidNotConfiguredError

    async def get_item_institution_id(self, access_token: str) -> str:
        raise PlaidNotConfiguredError

    async def get_institution_name(self, institution_id: str) -> str:
        raise PlaidNotConfiguredError

    async def remove_item(self, access_token: str) -> None:
        raise PlaidNotConfiguredError

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        raise PlaidNotConfiguredError

    async def sync_transactions(self, access_token: str) -> TransactionSyncResult:
        raise PlaidNotConfiguredError

    async def refresh_transactions(self, access_token: str) -> None:
        raise PlaidNotConfiguredError

    async def get_recurring_transactions(self, access_token: str) -> tuple[RecurringStream, ...]:
        raise PlaidNotConfiguredError


def classify_plaid_error(status: int | None, error_code: str) -> PlaidErrorKind:
    """Map a Plaid HTTP status/error code to a small safe error kind."""

    if status == 429 or error_code == "RATE_LIMIT_EXCEEDED":
        return "rate_limited"
    if error_code in _REAUTH_ERROR_CODES:
        return "reauth_required"
    if error_code in _UNSUPPORTED_CURRENCY_CODES:
        return "unsupported_currency"
    return "connection_error"


def _error_details(exc: ApiException) -> tuple[int | None, str]:
    status = getattr(exc, "status", None)
    if not isinstance(status, int):
        status = None

    body: Any = getattr(exc, "body", None)
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = {}
    if not isinstance(body, dict):
        body = {}

    error_code = body.get("error_code")
    return status, error_code if isinstance(error_code, str) else ""


class PlaidSdkGateway:
    """Plaid SDK adapter. All network calls are executed off the event loop."""

    def __init__(
        self,
        *,
        client_id: str,
        secret: str,
        env: str,
        timeout_seconds: float = 20.0,
    ) -> None:
        if not client_id or not secret:
            raise PlaidNotConfiguredError
        if env not in _PLAID_HOSTS:
            raise ValueError("Unsupported Plaid environment")
        configuration = Configuration(
            host=_PLAID_HOSTS[env],
            api_key={"clientId": client_id, "secret": secret},
        )
        self._client = plaid_api.PlaidApi(ApiClient(configuration))
        self._timeout = timeout_seconds

    @staticmethod
    def _call_sync(func: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except ApiException as exc:
            status, error_code = _error_details(exc)
            raise PlaidGatewayError(classify_plaid_error(status, error_code)) from None
        except Exception:
            # Network failures and malformed upstream responses are safe-mapped;
            # never surface urllib3 or SDK exception text.
            raise PlaidGatewayError("connection_error") from None

    async def _call(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(
            self._call_sync,
            func,
            *args,
            _request_timeout=self._timeout,
            **kwargs,
        )

    async def create_link_token(
        self,
        *,
        client_user_id: str,
        mode: LinkMode,
        access_token: str | None,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
    ) -> LinkTokenResult:
        request = self._build_link_token_request(
            client_user_id=client_user_id,
            mode=mode,
            access_token=access_token,
            client_name=client_name,
            webhook_url=webhook_url,
            redirect_uri=redirect_uri,
        )
        response = await self._call(self._client.link_token_create, request)
        link_token = getattr(response, "link_token", None)
        if not isinstance(link_token, str) or not link_token:
            raise PlaidGatewayError("connection_error")
        expiration = getattr(response, "expiration", None)
        return LinkTokenResult(
            link_token=link_token,
            expiration=expiration if isinstance(expiration, datetime) else None,
        )

    @staticmethod
    def _build_link_token_request(
        *,
        client_user_id: str,
        mode: LinkMode,
        access_token: str | None,
        client_name: str,
        webhook_url: str,
        redirect_uri: str,
    ) -> LinkTokenCreateRequest:
        kwargs: dict[str, Any] = {
            "client_name": client_name,
            "language": "en",
            "country_codes": [CountryCode("US")],
            "user": LinkTokenCreateRequestUser(client_user_id=client_user_id),
        }
        if webhook_url:
            kwargs["webhook"] = webhook_url
        if redirect_uri:
            kwargs["redirect_uri"] = redirect_uri

        if mode == "connect":
            if access_token is not None:
                raise ValueError("Connect mode must not include an access token")
            kwargs["products"] = [Products("transactions")]
            kwargs["transactions"] = LinkTokenTransactions(days_requested=180)
        elif mode == "update":
            if not access_token:
                raise ValueError("Update mode requires an access token")
            kwargs["access_token"] = access_token
            kwargs["update"] = LinkTokenCreateRequestUpdate(reauthorization_enabled=True)
        else:
            raise ValueError("Unsupported Link mode")
        return LinkTokenCreateRequest(**kwargs)

    async def exchange_public_token(self, public_token: str) -> ExchangeResult:
        request = ItemPublicTokenExchangeRequest(public_token=public_token)
        response = await self._call(self._client.item_public_token_exchange, request)
        access_token = getattr(response, "access_token", None)
        item_id = getattr(response, "item_id", None)
        if not isinstance(access_token, str) or not access_token:
            raise PlaidGatewayError("connection_error")
        if not isinstance(item_id, str) or not item_id:
            raise PlaidGatewayError("connection_error")
        return ExchangeResult(access_token=access_token, plaid_item_id=item_id)

    async def get_item_institution_id(self, access_token: str) -> str:
        request = ItemGetRequest(access_token=access_token)
        response = await self._call(self._client.item_get, request)
        item = getattr(response, "item", None)
        institution_id = getattr(item, "institution_id", None)
        if not isinstance(institution_id, str) or not institution_id:
            raise PlaidGatewayError("connection_error")
        return institution_id

    async def get_institution_name(self, institution_id: str) -> str:
        request = InstitutionsGetByIdRequest(
            institution_id=institution_id,
            country_codes=[CountryCode("US")],
        )
        response = await self._call(self._client.institutions_get_by_id, request)
        institution = getattr(response, "institution", None)
        name = getattr(institution, "name", None)
        if not isinstance(name, str) or not name:
            raise PlaidGatewayError("connection_error")
        return name

    async def remove_item(self, access_token: str) -> None:
        request = ItemRemoveRequest(access_token=access_token)
        await self._call(self._client.item_remove, request)

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        request = WebhookVerificationKeyGetRequest(key_id=key_id)
        response = await self._call(self._client.webhook_verification_key_get, request)
        key = getattr(response, "key", None)
        to_dict = getattr(key, "to_dict", None)
        raw = to_dict() if callable(to_dict) else key
        if not isinstance(raw, dict):
            raise PlaidGatewayError("connection_error")
        return {str(k): v for k, v in raw.items()}

    async def sync_transactions(self, access_token: str) -> TransactionSyncResult:
        """Fetch all pages from an empty cursor and strip raw payload fields."""

        options = TransactionsSyncRequestOptions(
            include_personal_finance_category=True,
            personal_finance_category_version="v2",
        )
        cursor: str | None = None
        collected: list[SpendTxn] = []

        for page in range(TRANSACTIONS_SYNC_MAX_PAGES):
            request_kwargs: dict[str, Any] = {
                "access_token": access_token,
                "count": TRANSACTIONS_SYNC_COUNT,
                "options": options,
            }
            if cursor:
                request_kwargs["cursor"] = cursor
            request = TransactionsSyncRequest(**request_kwargs)
            response = await self._call(self._client.transactions_sync, request)

            added = _field(response, "added", []) or []
            for raw in added:
                txn = _extract_spend_txn(raw)
                if txn is not None:
                    collected.append(txn)

            has_more = _field(response, "has_more", False) is True
            next_cursor = _optional_str(_field(response, "next_cursor"))
            if not has_more:
                return TransactionSyncResult(transactions=tuple(collected), truncated=False)
            if not next_cursor or next_cursor == cursor or page == TRANSACTIONS_SYNC_MAX_PAGES - 1:
                return TransactionSyncResult(transactions=tuple(collected), truncated=True)
            cursor = next_cursor
        return TransactionSyncResult(transactions=tuple(collected), truncated=True)

    async def refresh_transactions(self, access_token: str) -> None:
        request = TransactionsRefreshRequest(access_token=access_token)
        await self._call(self._client.transactions_refresh, request)

    async def get_recurring_transactions(self, access_token: str) -> tuple[RecurringStream, ...]:
        request = TransactionsRecurringGetRequest(
            access_token=access_token,
            options=TransactionsRecurringGetRequestOptions(
                include_personal_finance_category=True,
                personal_finance_category_version="v2",
            ),
        )
        response = await self._call(self._client.transactions_recurring_get, request)
        outflow = _field(response, "outflow_streams", []) or []
        streams: list[RecurringStream] = []
        for raw in outflow:
            stream = _extract_recurring_stream(raw)
            if stream is not None:
                streams.append(stream)
        return tuple(streams)

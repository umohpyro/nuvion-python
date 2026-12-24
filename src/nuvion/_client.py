from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
from typing import Any, AsyncIterator, Dict, Iterator, List, Mapping, Optional, Tuple

import httpx

from ._errors import NuvionApiError, NuvionConnectionError, NuvionError, Validation
from ._resources import (
    AccountDetails,
    Accounts,
    AsyncTransfers,
    BankCodes,
    BusinessCategories,
    CardFundingAccount,
    Cards,
    Documents,
    Rfis,
    Counterparties,
    Entities,
    FundingSessions,
    FxQuotes,
    PaymentDetails,
    SyncTransfers,
    Webhooks,
)

VERSION = "0.3.0"

#: Both environments issue keys that start with ``nv_live_``, so the key cannot say which one it is for.
HOSTS = {
    "sandbox": "https://api.nuvion.dev",
    "production": "https://api.nuvion.co",
}

_PRINTABLE = re.compile(r"[!-~]+")
_MAX_SAFE_INTEGER = 2**53 - 1


class _Core:
    """What both clients share: the checks on the options, building a request, and reading the answer."""

    def __init__(
        self,
        api_key: str,
        environment: str,
        api_version: Optional[str],
        timeout: float,
        max_read_retries: int,
        retry_delay: float,
    ) -> None:
        if not isinstance(api_key, str) or api_key == "":
            raise ValueError("api_key is required: a Nuvion secret key.")
        # Nuvion answers 401 to a publishable key; say why before sending it.
        if "_pk_" in api_key:
            raise ValueError("This is a publishable key. The Nuvion API needs a secret key.")
        # Spaces or line breaks would break the header, or add one of their own.
        if not _PRINTABLE.fullmatch(api_key):
            raise ValueError("api_key has spaces or line breaks in it. Copy the key again.")
        if not isinstance(environment, str) or environment not in HOSTS:
            raise ValueError('environment is required: "sandbox" or "production".')
        if api_version is not None and not (isinstance(api_version, str) and _PRINTABLE.fullmatch(api_version)):
            raise ValueError("api_version must be a date such as 2026-02-06.")
        # Name-mangled and left out of repr(), so the key does not show when the client is printed or logged.
        self.__api_key = api_key
        self.environment: str = environment
        self._base_url = HOSTS[environment]
        self._api_version = api_version
        self._timeout = timeout
        self._max_read_retries = max(0, int(max_read_retries))
        self._retry_delay = max(0.0, float(retry_delay))

    def __repr__(self) -> str:
        return f"{type(self).__name__}(environment={self.environment!r})"

    def _prepare(
        self, method: str, path: str, query: Optional[Mapping[str, Any]], body: Optional[Mapping[str, Any]]
    ) -> Tuple[str, str, Dict[str, str], Dict[str, str], Optional[bytes]]:
        method = method.upper()
        if body is not None:
            _check_amounts(body)
        params = {k: _query_value(v) for k, v in (query or {}).items() if v is not None}
        headers = {
            "Authorization": f"Bearer {self.__api_key}",
            "Accept": "application/json",
            "User-Agent": f"nuvion-python/{VERSION}",
        }
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(body, separators=(",", ":")).encode()
        if self._api_version:
            headers["X-API-Version"] = self._api_version
        return method, self._base_url + path, params, headers, content

    def _attempts(self, method: str) -> int:
        # Writes are sent once: a retried write can move money twice or create a second record.
        return self._max_read_retries + 1 if method == "GET" else 1

    def _wait(self, attempt: int, retry_after: Optional[str]) -> float:
        if retry_after is not None and retry_after.strip():
            try:
                seconds = float(retry_after)
            except ValueError:
                seconds = math.nan
            if math.isfinite(seconds):
                return min(max(seconds, 0.0), 30.0)
        # Random jitter spreads out clients that failed at the same moment.
        return float(self._retry_delay * 2 ** (attempt - 1) * (0.5 + random.random() / 2))

    @staticmethod
    def _connection_error(method: str, path: str, error: Exception) -> NuvionConnectionError:
        why = "timed out" if isinstance(error, httpx.TimeoutException) else "failed"
        extra = "" if method == "GET" else " Nuvion may have acted: look the record up before sending it again."
        return NuvionConnectionError(f"{method} {path} {why} with no answer from Nuvion.{extra}")

    @staticmethod
    def _result(res: httpx.Response) -> Any:
        request_id = res.headers.get("x-request-id")
        try:
            payload = res.json() if res.content else None
        except ValueError:
            payload = None
        if res.is_success:
            if not isinstance(payload, dict):
                raise NuvionApiError(res.status_code, None, "Nuvion sent a response that is not JSON.", [], request_id)
            return payload.get("data")
        raise _to_error(res.status_code, payload, request_id)


def _retryable(status: int) -> bool:
    return status in (408, 429) or status >= 500


def _query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _to_error(status: int, payload: Any, request_id: Optional[str]) -> NuvionApiError:
    p = payload if isinstance(payload, dict) else {}
    type_ = p.get("type") if isinstance(p.get("type"), str) else None
    message = p["message"] if isinstance(p.get("message"), str) else f"Nuvion returned HTTP {status}."
    validations: List[Validation] = p["validations"] if isinstance(p.get("validations"), list) else []
    # Name the fields Nuvion objected to: that is what makes a refusal fixable.
    fields = []
    for v in validations:
        for field, d in (v.items() if isinstance(v, dict) else []):
            d = d if isinstance(d, dict) else {}
            fields.append(f"{field}: {d.get('message') or d.get('type') or 'invalid'}")
    if fields:
        message += f" ({'; '.join(fields)})"
    return NuvionApiError(status, type_, message, validations, request_id)


def _check_amounts(value: Any, path: str = "") -> None:
    """
    Amounts are integers in the smallest currency unit. A float would be rounded somewhere along the way, so it is
    refused before anything is sent, anywhere in the body.
    """
    if isinstance(value, Mapping):
        items: Any = ((k, v, f"{path}.{k}" if path else str(k)) for k, v in value.items())
    elif isinstance(value, (list, tuple)):
        items = ((i, v, f"{path}[{i}]") for i, v in enumerate(value))
    else:
        return
    for key, v, at in items:
        if isinstance(v, (Mapping, list, tuple)):
            _check_amounts(v, at)
        elif isinstance(key, str) and "amount" in key and v is not None:
            if not (isinstance(v, int) and not isinstance(v, bool) and abs(v) <= _MAX_SAFE_INTEGER):
                raise TypeError(f"{at} must be an integer in the smallest currency unit (10000 is 100.00), not {v!r}.")


def _event_target(event: Mapping[str, Any]) -> Tuple[str, str, Dict[str, str]]:
    name = str((event or {}).get("event") or "")
    group = name.split(".")[0]
    data = (event or {}).get("data") or {}
    # accounts.created and account_details.created nest the record one level down. Transfer events also carry an
    # `account`, a summary of the account the money moved in, so the unwrap is only for these two groups.
    nested = data.get("account") if group == "accounts" else data.get("account_details") if group == "account_details" else None
    d = nested if isinstance(nested, dict) else data
    record_id = (d.get("funding_session_id") or d.get("id")) if group == "funding_sessions" else d.get("id")
    if not isinstance(record_id, str) or record_id == "":
        raise NuvionError(f"The {name} event carries no record id (a test event carries only webhook_id).")
    kinds = {
        "inflows": "transfers",
        "outflows": "transfers",
        "funding_sessions": "funding_sessions",
        "accounts": "accounts",
        "account_details": "account_details",
        "entities": "entities",
    }
    if group not in kinds:
        raise NuvionError(f"This release cannot fetch the record of a {name} event.")
    query = {"entity_id": d["entity_id"]} if isinstance(d.get("entity_id"), str) and group != "entities" else {}
    return kinds[group], record_id, query


def _records(page: Mapping[str, Any]) -> Any:
    return page.get("data") or page.get("cards") or page.get("payments") or []


class Nuvion(_Core):
    """
    The Nuvion API client.

    ``environment`` is required, with no default: ``"sandbox"`` or ``"production"``. Reads (GET) are retried on 408,
    429, 5xx and network failures; writes are sent once. Use it as a context manager, or call ``close()``.
    """

    def __init__(
        self,
        api_key: str,
        environment: str,
        *,
        api_version: Optional[str] = None,
        timeout: float = 30.0,
        max_read_retries: int = 2,
        retry_delay: float = 0.5,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        """
        :param api_key: a secret key. A publishable key (``_pk_``) is refused before anything is sent.
        :param environment: ``"sandbox"`` or ``"production"``.
        :param api_version: pins an ``X-API-Version``, such as ``"2026-02-06"``. Without it, Nuvion uses its latest.
        :param timeout: seconds to wait for each answer.
        :param max_read_retries: how many times a read is tried again. Writes are never retried.
        :param retry_delay: the first wait between read retries, in seconds, doubled each time.
        :param http_client: an ``httpx.Client`` to use instead of one of its own.
        """
        super().__init__(api_key, environment, api_version, timeout, max_read_retries, retry_delay)
        self._owns_http = http_client is None
        self._http = http_client if http_client is not None else httpx.Client()
        self.accounts = Accounts(self)
        self.account_details = AccountDetails(self)
        self.counterparties = Counterparties(self)
        self.payment_details = PaymentDetails(self)
        self.fx_quotes = FxQuotes(self)
        self.transfers = SyncTransfers(self)
        self.funding_sessions = FundingSessions(self)
        self.entities = Entities(self)
        self.bank_codes = BankCodes(self)
        self.rfis = Rfis(self)
        self.documents = Documents(self)
        self.cards = Cards(self)
        self.card_funding_account = CardFundingAccount(self)
        self.business_categories = BusinessCategories(self)
        self.webhooks = Webhooks(self)

    def request(
        self, method: str, path: str, *, query: Optional[Mapping[str, Any]] = None, body: Optional[Mapping[str, Any]] = None
    ) -> Any:
        """
        Sends a request and returns the response's ``data``. Reaches any endpoint, with the same auth, errors and
        retry rules as the methods.
        """
        method, url, params, headers, content = self._prepare(method, path, query, body)
        attempts = self._attempts(method)
        attempt = 1
        while True:
            try:
                res = self._http.request(
                    method, url, params=params, headers=headers, content=content, timeout=self._timeout, follow_redirects=False
                )
            except httpx.TransportError as e:
                if attempt < attempts:
                    time.sleep(self._wait(attempt, None))
                    attempt += 1
                    continue
                raise self._connection_error(method, path, e) from e
            if _retryable(res.status_code) and attempt < attempts:
                res.close()
                time.sleep(self._wait(attempt, res.headers.get("retry-after")))
                attempt += 1
                continue
            return self._result(res)

    def _paginate(self, path: str, query: Mapping[str, Any]) -> Iterator[Any]:
        q = dict(query)
        while True:
            page = self.request("GET", path, query=q) or {}
            # The card lists name their records `cards` and `payments`, with `pagination` beside them.
            yield from _records(page)
            p = (page.get("meta") or {}).get("pagination") or page.get("pagination") or {}
            cursor = p.get("next_cursor")
            # has_next is the signal; a cursor alone is not.
            if not p.get("has_next") or not isinstance(cursor, str) or cursor == "":
                return
            q["cursor"] = cursor

    def _sleep(self, attempt: int) -> None:
        time.sleep(self._wait(attempt, None))

    def retrieve_event_record(self, event: Mapping[str, Any]) -> Any:
        """
        Nuvion's current record for a verified webhook event: the transfer for ``inflows.*`` and ``outflows.*``, the
        session for ``funding_sessions.*``, the account, account details or entity for theirs. A signature proves who
        sent an event, not that it is current or that it is for you, so act on this record rather than the event body.
        """
        kind, record_id, query = _event_target(event)
        return getattr(self, kind).get(record_id, **query)

    def close(self) -> None:
        """Closes the HTTP client, if this client made it."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "Nuvion":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncNuvion(_Core):
    """
    The Nuvion API client for asyncio, with the same methods as ``Nuvion``: await each call, and walk ``all()`` with
    ``async for``. Use it as an async context manager, or call ``aclose()``.
    """

    def __init__(
        self,
        api_key: str,
        environment: str,
        *,
        api_version: Optional[str] = None,
        timeout: float = 30.0,
        max_read_retries: int = 2,
        retry_delay: float = 0.5,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        """The options are those of ``Nuvion``; ``http_client`` is an ``httpx.AsyncClient``."""
        super().__init__(api_key, environment, api_version, timeout, max_read_retries, retry_delay)
        self._owns_http = http_client is None
        self._http = http_client if http_client is not None else httpx.AsyncClient()
        self.accounts = Accounts(self)
        self.account_details = AccountDetails(self)
        self.counterparties = Counterparties(self)
        self.payment_details = PaymentDetails(self)
        self.fx_quotes = FxQuotes(self)
        self.transfers = AsyncTransfers(self)
        self.funding_sessions = FundingSessions(self)
        self.entities = Entities(self)
        self.bank_codes = BankCodes(self)
        self.rfis = Rfis(self)
        self.documents = Documents(self)
        self.cards = Cards(self)
        self.card_funding_account = CardFundingAccount(self)
        self.business_categories = BusinessCategories(self)
        self.webhooks = Webhooks(self)

    async def request(
        self, method: str, path: str, *, query: Optional[Mapping[str, Any]] = None, body: Optional[Mapping[str, Any]] = None
    ) -> Any:
        """See ``Nuvion.request``."""
        method, url, params, headers, content = self._prepare(method, path, query, body)
        attempts = self._attempts(method)
        attempt = 1
        while True:
            try:
                res = await self._http.request(
                    method, url, params=params, headers=headers, content=content, timeout=self._timeout, follow_redirects=False
                )
            except httpx.TransportError as e:
                if attempt < attempts:
                    await asyncio.sleep(self._wait(attempt, None))
                    attempt += 1
                    continue
                raise self._connection_error(method, path, e) from e
            if _retryable(res.status_code) and attempt < attempts:
                await res.aclose()
                await asyncio.sleep(self._wait(attempt, res.headers.get("retry-after")))
                attempt += 1
                continue
            return self._result(res)

    async def _paginate(self, path: str, query: Mapping[str, Any]) -> AsyncIterator[Any]:
        q = dict(query)
        while True:
            page = await self.request("GET", path, query=q) or {}
            for record in _records(page):
                yield record
            p = (page.get("meta") or {}).get("pagination") or page.get("pagination") or {}
            cursor = p.get("next_cursor")
            if not p.get("has_next") or not isinstance(cursor, str) or cursor == "":
                return
            q["cursor"] = cursor

    async def _sleep(self, attempt: int) -> None:
        await asyncio.sleep(self._wait(attempt, None))

    async def retrieve_event_record(self, event: Mapping[str, Any]) -> Any:
        """See ``Nuvion.retrieve_event_record``."""
        kind, record_id, query = _event_target(event)
        return await getattr(self, kind).get(record_id, **query)

    async def aclose(self) -> None:
        """Closes the HTTP client, if this client made it."""
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncNuvion":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

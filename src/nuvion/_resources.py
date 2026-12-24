"""
The API's resources. Each class is written once for both clients: on ``Nuvion`` a method returns the response's
``data``, on ``AsyncNuvion`` it returns an awaitable of it, and ``all()`` is an iterator or an async iterator.
Pass ``entity_id`` to act for a direct child entity: the SDK puts it in the query for reads and in the body for writes.
"""

from __future__ import annotations

from typing import Any, AsyncIterator, Awaitable, Dict, Generic, Iterator, Mapping, Optional, Protocol, TypeVar
from urllib.parse import quote

from ._errors import (
    NuvionApiError,
    NuvionConnectionError,
    NuvionError,
    TransferOutcomeUnknownError,
    TransferReferenceConflictError,
)

R = TypeVar("R", covariant=True)  # what a call gives: the data, or an awaitable of it
I = TypeVar("I", covariant=True)  # what all() gives: an iterator, or an async iterator


class _Client(Protocol[R, I]):
    def request(self, method: str, path: str, *, query: Optional[Mapping[str, Any]] = ..., body: Optional[Mapping[str, Any]] = ...) -> R: ...

    def _paginate(self, path: str, query: Mapping[str, Any]) -> I: ...


def _id(value: str) -> str:
    """An id for a URL path: required, and encoded so it cannot change the path."""
    if not isinstance(value, str) or value == "":
        raise ValueError("An id is required.")
    return quote(value, safe="")


class _Resource(Generic[R, I]):
    def __init__(self, client: _Client[R, I]) -> None:
        self._c = client

    def _get(self, path: str, query: Mapping[str, Any]) -> R:
        return self._c.request("GET", path, query=query)

    def _send(self, method: str, path: str, body: Optional[Mapping[str, Any]]) -> R:
        return self._c.request(method, path, body=body)


class Accounts(_Resource[R, I]):
    """Accounts and their balances (``balance.available``, ``balance.current``, in the smallest unit)."""

    def create(self, **params: Any) -> R:
        """The answer holds the new account under ``account``."""
        return self._send("POST", "/accounts", params)

    def get(self, account_id: str, **query: Any) -> R:
        """The answer holds the account under ``account``, with its ``entity`` and ``account_details``."""
        return self._get(f"/accounts/{_id(account_id)}", query)

    def list(self, **query: Any) -> R:
        """One page: records under ``data``, cursors under ``meta.pagination``."""
        return self._get("/accounts", query)

    def all(self, **query: Any) -> I:
        """Every account, page by page."""
        return self._c._paginate("/accounts", query)

    def update(self, account_id: str, **params: Any) -> R:
        """Nuvion answers with the account as it was before the change; ``get`` it to read the new values."""
        return self._send("PATCH", f"/accounts/{_id(account_id)}", params)

    def statements(self, account_id: str, **query: Any) -> R:
        """One month, or a range within one month. The next page's cursor is ``pagination.next_cursor``."""
        return self._get(f"/accounts/{_id(account_id)}/statements", query)

    def delete(self, account_id: str, **params: Any) -> R:
        """
        The balance must be zero first; Nuvion answers 500 otherwise. Cards on the account stay active. ``entity_id``
        goes in the body: Nuvion ignores it in the query on a DELETE.
        """
        return self._send("DELETE", f"/accounts/{_id(account_id)}", params or None)


class AccountDetails(_Resource[R, I]):
    """
    The bank coordinates (or wallet address) of an account, for payers to send money to directly. Each account holds
    one set, bound for good once created.
    """

    def create(self, **params: Any) -> R:
        """The answer holds the details under ``account_details``; they start ``pending`` and become ``active``."""
        return self._send("POST", "/account-details", params)

    def get(self, account_details_id: str, **query: Any) -> R:
        """The answer holds them under ``account_detail``, with the entity and the account."""
        return self._get(f"/account-details/{_id(account_details_id)}", query)

    def list(self, **query: Any) -> R:
        """
        One page, filtered by ``account_id`` or ``status``. This list sends no ``next_cursor``, so there is no
        ``all()``: ask for up to 100 with ``limit``, or filter by ``account_id``.
        """
        return self._get("/account-details", query)


class Counterparties(_Resource[R, I]):
    """
    The people and businesses an entity pays. Creating one is not deduplicated by Nuvion, so it is sent once and a
    failure without an answer leaves you to check the list before creating another.
    """

    def create(self, **params: Any) -> R:
        return self._send("POST", "/counterparties", params)

    def get(self, counterparty_id: str, **query: Any) -> R:
        return self._get(f"/counterparties/{_id(counterparty_id)}", query)

    def list(self, **query: Any) -> R:
        return self._get("/counterparties", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/counterparties", query)

    def update(self, counterparty_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/counterparties/{_id(counterparty_id)}", params)

    def deactivate(self, counterparty_id: str, **params: Any) -> R:
        """
        Cannot be undone through the API. Nuvion still accepts transfers to an inactive counterparty, so check its
        ``status`` before you pay it.
        """
        return self._send("POST", f"/counterparties/{_id(counterparty_id)}/deactivate", params or None)

    def payment_details(self, counterparty_id: str, **query: Any) -> R:
        """Oldest first, 20 a page. Filters: ``scheme``, ``currency``, ``country``, ``account_number``."""
        return self._get(f"/counterparties/{_id(counterparty_id)}/payment-details", query)

    def all_payment_details(self, counterparty_id: str, **query: Any) -> I:
        return self._c._paginate(f"/counterparties/{_id(counterparty_id)}/payment-details", query)


class PaymentDetails(_Resource[R, I]):
    """Where a counterparty is paid: a bank account, a mobile money number, a wallet, or a Nuvion account (book)."""

    def create(self, **params: Any) -> R:
        return self._send("POST", "/payment-details", params)

    def get(self, payment_detail_id: str, **query: Any) -> R:
        return self._get(f"/payment-details/{_id(payment_detail_id)}", query)

    def update(self, payment_detail_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/payment-details/{_id(payment_detail_id)}", params)


class FxQuotes(_Resource[R, I]):
    """A rate held for a short time (``quote.valid_for`` seconds), to pass to a transfer as ``fx_quote_id``."""

    def create(self, **params: Any) -> R:
        return self._send("POST", "/fx-quotes", params)

    def get(self, quote_id: str, **query: Any) -> R:
        return self._get(f"/fx-quotes/{_id(quote_id)}", query)


class Transfers(_Resource[R, I]):
    """Money out of (and, for reading, into) the entity's accounts."""

    def create(self, **params: Any) -> R:
        """
        Sends money: ``payment_type`` picks the rail (``bank-transfer``, ``momo-transfer``, ``stablecoin-transfer``,
        ``book-transfer``, ``wallet-transfer`` for Zelle and Alipay). Sent once and never retried. Prefer ``send``, which finds out what happened when the
        answer is lost.
        """
        return self._send("POST", "/transfers", params)

    def get(self, transfer_id: str, **query: Any) -> R:
        """Also takes the id of an inflow, such as the ``id`` in an ``inflows.completed`` webhook."""
        return self._get(f"/transfers/{_id(transfer_id)}", query)

    def list(self, **query: Any) -> R:
        """Filters include ``type`` (``inflow``, ``outflow``), ``status``, ``account_id`` and ``unique_reference``."""
        return self._get("/transfers", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/transfers", query)


# What transfers.send does after a failed create, shared by both clients.


def _send_start(params: Mapping[str, Any], attempts: int) -> int:
    reference = params.get("unique_reference")
    if not isinstance(reference, str) or reference == "":
        raise ValueError("unique_reference is required: it is what stops a resend from paying twice.")
    return max(1, int(attempts))


def _failure(e: Exception) -> Optional[str]:
    """'unknown' when Nuvion may have acted, 'duplicate' on a 409, None for an error to raise as it came."""
    if isinstance(e, NuvionConnectionError) or (isinstance(e, NuvionApiError) and e.is_outcome_unknown):
        return "unknown"
    if isinstance(e, NuvionApiError) and e.is_duplicate:
        return "duplicate"
    return None


def _lookup_query(params: Mapping[str, Any]) -> Dict[str, Any]:
    query: Dict[str, Any] = {"unique_reference": params["unique_reference"], "limit": 10}
    if params.get("entity_id"):
        query["entity_id"] = params["entity_id"]
    return query


def _pick(page: Any, params: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    for t in (page or {}).get("data") or []:
        if t.get("unique_reference") == params["unique_reference"] and t.get("type") != "inflow":
            return dict(t)
    return None


def _settle(found: Optional[Dict[str, Any]], error: Exception, kind: str, params: Mapping[str, Any]) -> Dict[str, Any]:
    if found is not None:
        payment_type = found.get("payment_type")
        same = (
            found.get("account_id") == params.get("account_id")
            and found.get("amount") == params.get("amount")
            and found.get("currency") == params.get("currency")
            and (params.get("payment_type") if payment_type is None else payment_type) == params.get("payment_type")
        )
        if not same:
            raise TransferReferenceConflictError(found)
        return found
    if kind == "duplicate":
        raise error
    raise TransferOutcomeUnknownError(params["unique_reference"]) from error




class SyncTransfers(Transfers[Any, Iterator[Any]]):
    _c: Any

    def send(self, *, attempts: int = 3, **params: Any) -> Dict[str, Any]:
        """
        Sends money at most once, and finds out what happened when the answer is lost. Prefer it to ``create``.

        - No answer, a timeout, a 429 or a 5xx: sends again with the same ``unique_reference``, up to ``attempts``
          times with backoff. Nuvion refuses a second transfer with a reference it has seen, so this cannot pay twice.
        - A 409 for that reference: returns the transfer that already has it, if its account, amount, currency and
          payment type match; otherwise raises ``TransferReferenceConflictError``.
        - Still no answer after the last attempt: looks the reference up, returns the transfer if it exists, and
          otherwise raises ``TransferOutcomeUnknownError``.
        - Any other error (a 4xx refusal) is raised as it came, and nothing was sent.

        The transfer it returns may be one that already failed: check ``status``. Use a new ``unique_reference`` for
        each payment and save it before calling.
"""
        attempts = _send_start(params, attempts)
        attempt = 1
        while True:
            try:
                return dict(self.create(**params))
            except (NuvionApiError, NuvionConnectionError) as e:
                kind = _failure(e)
                if kind is None:
                    raise
                if kind == "unknown" and attempt < attempts:
                    self._c._sleep(attempt)
                    attempt += 1
                    continue
                try:
                    found = _pick(self.list(**_lookup_query(params)), params)
                except NuvionError as lookup:
                    if kind == "duplicate":
                        raise e from None
                    raise TransferOutcomeUnknownError(params["unique_reference"]) from lookup
                return _settle(found, e, kind, params)


class AsyncTransfers(Transfers[Awaitable[Any], AsyncIterator[Any]]):
    _c: Any

    async def send(self, *, attempts: int = 3, **params: Any) -> Dict[str, Any]:
        """
        Sends money at most once, and finds out what happened when the answer is lost. Prefer it to ``create``.

        - No answer, a timeout, a 429 or a 5xx: sends again with the same ``unique_reference``, up to ``attempts``
          times with backoff. Nuvion refuses a second transfer with a reference it has seen, so this cannot pay twice.
        - A 409 for that reference: returns the transfer that already has it, if its account, amount, currency and
          payment type match; otherwise raises ``TransferReferenceConflictError``.
        - Still no answer after the last attempt: looks the reference up, returns the transfer if it exists, and
          otherwise raises ``TransferOutcomeUnknownError``.
        - Any other error (a 4xx refusal) is raised as it came, and nothing was sent.

        The transfer it returns may be one that already failed: check ``status``. Use a new ``unique_reference`` for
        each payment and save it before calling.
"""
        attempts = _send_start(params, attempts)
        attempt = 1
        while True:
            try:
                return dict(await self.create(**params))
            except (NuvionApiError, NuvionConnectionError) as e:
                kind = _failure(e)
                if kind is None:
                    raise
                if kind == "unknown" and attempt < attempts:
                    await self._c._sleep(attempt)
                    attempt += 1
                    continue
                try:
                    found = _pick(await self.list(**_lookup_query(params)), params)
                except NuvionError as lookup:
                    if kind == "duplicate":
                        raise e from None
                    raise TransferOutcomeUnknownError(params["unique_reference"]) from lookup
                return _settle(found, e, kind, params)



class FundingSessions(_Resource[R, I]):
    """
    Collect money into an account: ``open-banking`` (returns a hosted ``checkout_url``), ``momo``, ``interac`` and
    ``crypto``. A create is sent once and never retried: if it fails with no answer, list sessions before creating
    another.
    """

    def create(self, **params: Any) -> R:
        return self._send("POST", "/funding-sessions", params)

    def get(self, session_id: str, **query: Any) -> R:
        return self._get(f"/funding-sessions/{_id(session_id)}", query)

    def list(self, **query: Any) -> R:
        return self._get("/funding-sessions", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/funding-sessions", query)

    def update(self, session_id: str, **params: Any) -> R:
        """
        Interac only: asks Nuvion to check with the bank, so the session moves on. A session that has already settled
        or failed answers 400 ``error_funding_request_not_pending``. Pass ``meta={"security_answer": ...}`` when
        Nuvion asks a security question. Untested in the sandbox.
        """
        return self._send("PATCH", f"/funding-sessions/{_id(session_id)}", params or None)


class Entities(_Resource[R, I]):
    """The entity behind the key, and the child entities it created."""

    def get(self, entity_id: str) -> R:
        """The path id picks the entity; no ``entity_id`` query is needed."""
        return self._get(f"/entities/{_id(entity_id)}", {})

    def list(self, **query: Any) -> R:
        """Filters: ``name``, ``type``."""
        return self._get("/entities", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/entities", query)

    def create_individual(self, **params: Any) -> R:
        """A child individual entity. See the Nuvion reference for the profile fields."""
        return self._send("POST", "/individual-entities", params)

    def update_individual(self, entity_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/individual-entities/{_id(entity_id)}", params)

    def create_business(self, **params: Any) -> R:
        """A child business entity. See the Nuvion reference for the profile fields."""
        return self._send("POST", "/business-entities", params)

    def update_business(self, entity_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/business-entities/{_id(entity_id)}", params)

    def onboarding_progress(self, entity_id: str) -> R:
        """What is still missing before an entity can be submitted for review."""
        _id(entity_id)
        return self._get("/onboarding-progress", {"entity_id": entity_id})

    def submit_for_review(self, entity_id: str) -> R:
        """Sends an ``incomplete`` entity for KYC or KYB review."""
        _id(entity_id)
        return self._send("POST", "/onboarding-submissions", {"entity_id": entity_id})


class BankCodes(_Resource[R, I]):
    def get(self, country: str) -> R:
        """The banks of a country (ISO 3166 alpha-2, such as ``"NG"``), with the codes a bank payment detail needs."""
        return self._get(f"/bank-codes/{_id(country)}", {})


class Rfis(_Resource[R, I]):
    """Requests for information: what Nuvion needs before it can continue onboarding or a held payment."""

    def get(self, rfi_id: str, **query: Any) -> R:
        return self._get(f"/rfis/{_id(rfi_id)}", query)

    def list(self, **query: Any) -> R:
        """One page, newest first. Filters: ``status``, ``resource_type``, ``resource_id``, ``group_id``."""
        return self._get("/rfis", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/rfis", query)

    def respond(self, rfi_id: str, **params: Any) -> R:
        """
        Answers an ``open`` request: ``information``, ``response_fields`` or ``document_ids``, or ``cannot_respond``
        on its own. Upload any files with ``documents.upload`` first.
        """
        return self._send("PATCH", f"/rfis/{_id(rfi_id)}", params)


class Cards(_Resource[R, I]):
    def create_disposable(self, **params: Any) -> R:
        """
        A single-use card. Each call debits a creation fee and is not idempotent: after a failure, ``list`` the
        account's cards before you try again.
        """
        return self._send("POST", "/disposable-cards", params)

    def create_virtual(self, **params: Any) -> R:
        """A reusable card. Fee and retry rules as for ``create_disposable``."""
        return self._send("POST", "/virtual-cards", params)

    def creation_fee(self, account_id: str, **query: Any) -> R:
        """The fee, in the smallest unit, to create a card from this account. ``currency`` is required."""
        return self._get(f"/card-creation-fee/{_id(account_id)}", query)

    def list(self, **query: Any) -> R:
        """Newest first, under ``cards`` with ``pagination``. Filter: ``account_id``."""
        return self._get("/cards", query)

    def all(self, **query: Any) -> I:
        # shortcut: Nuvion's later card pages come back empty, so ask for the most one page holds; more than 100 cards
        # need a filter by account_id until that is fixed.
        return self._c._paginate("/cards", {"limit": 100, **query})

    def get(self, card_id: str, **query: Any) -> R:
        """The answer holds the card ``number`` and ``cvv``: never log or store them."""
        return self._get(f"/card-details/{_id(card_id)}", query)

    def transactions(self, card_id: str, **query: Any) -> R:
        """Under ``payments`` with ``pagination``."""
        return self._get(f"/card-transactions/{_id(card_id)}", query)

    def all_transactions(self, card_id: str, **query: Any) -> I:
        return self._c._paginate(f"/card-transactions/{_id(card_id)}", query)

    def freeze(self, card_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/card-details/{_id(card_id)}/freeze", params or None)

    def unfreeze(self, card_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/card-details/{_id(card_id)}/unfreeze", params or None)

    def reassign(self, card_id: str, **params: Any) -> R:
        """Moves the card to another account (``account_id``) of the same entity."""
        return self._send("PATCH", f"/cards/{_id(card_id)}/account", params)

    def delete(self, card_id: str, **params: Any) -> R:
        """Cannot be undone."""
        return self._send("DELETE", f"/card-details/{_id(card_id)}", params or None)


class CardFundingAccount(_Resource[R, I]):
    """
    The account that funds just-in-time card transactions. Beta, sandbox only, one per business. Read it with
    ``accounts.get``.
    """

    def create(self, **params: Any) -> R:
        return self._send("POST", "/card-funding-account", params)

    def update(self, account_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/card-funding-account/{_id(account_id)}", params)


class BusinessCategories(_Resource[R, I]):
    def list(self, **query: Any) -> R:
        """Every category in one answer (about 80 KB), so cache it. Filters: ``code``, ``search``."""
        return self._get("/business-categories", query)


class Documents(_Resource[R, I]):
    def upload(self, **params: Any) -> R:
        """``entity_id``, ``key``, ``file`` (base64), ``file_back``, ``description``, ``meta``, ``link_to_identity``."""
        return self._send("POST", "/documents", params)


class Webhooks(_Resource[R, I]):
    """Webhook endpoints (``/entity-webhooks``) and their delivery logs. To check an incoming event, use ``verify_webhook``."""

    def create(self, **params: Any) -> R:
        """The answer carries ``secret`` this one time."""
        return self._send("POST", "/entity-webhooks", params)

    def get(self, webhook_id: str, **query: Any) -> R:
        return self._get(f"/entity-webhooks/{_id(webhook_id)}", query)

    def list(self, **query: Any) -> R:
        return self._get("/entity-webhooks", query)

    def all(self, **query: Any) -> I:
        return self._c._paginate("/entity-webhooks", query)

    def update(self, webhook_id: str, **params: Any) -> R:
        return self._send("PATCH", f"/entity-webhooks/{_id(webhook_id)}", params)

    def delete(self, webhook_id: str, **params: Any) -> R:
        """``entity_id`` goes in the body: Nuvion ignores it in the query on a DELETE and uses the key's own entity."""
        return self._send("DELETE", f"/entity-webhooks/{_id(webhook_id)}", params or None)

    def test(self, **params: Any) -> R:
        """One test delivery to an endpoint. Nuvion's answer is the delivery log."""
        return self._send("POST", "/webhook-tests", params)

    def logs(self, **query: Any) -> R:
        """Delivery attempts, newest first. Filters: ``entity_webhook_id``, ``event_id``, ``created_from``, ``created_to``."""
        return self._get("/webhook-logs", query)

    def all_logs(self, **query: Any) -> I:
        return self._c._paginate("/webhook-logs", query)

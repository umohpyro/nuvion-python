# Changelog

All notable changes are listed here. The project follows [semantic versioning](https://semver.org).

## 0.4.0 - 2026-12-24

- Add cards, the card funding account (beta) and business categories.
- Add `accounts.delete`, `counterparties.deactivate`, `counterparties.payment_details`, `entities.onboarding_progress`, `entities.submit_for_review` and `webhooks.test`.

## 0.3.0 - 2026-12-24

- Zelle and Alipay payouts: the `wallet-transfer` payment type and payment method.
- Requests for information: list, get and respond.
- KYC document upload (`POST /documents`), which answering a document request needs.

## 0.1.1 - 2026-12-08

- The README links to the changelog and licence now work on the PyPI page. No code changes.

## 0.1.0 - 2026-12-08

First release.

- `Nuvion` and `AsyncNuvion` clients for the Nuvion sandbox and production, built on `httpx`, with secret keys only, an explicit environment with no default, an optional API version, and the key kept out of `repr()`, errors and logs.
- `NuvionApiError` carries the status, Nuvion's `type`, `message`, `validations` and request id; `NuvionConnectionError` is a request that got no answer.
- Reads retry on 408, 429, 5xx and network failures with backoff and jitter, honouring `Retry-After` up to 30 seconds; writes are sent once.
- `transfers.send`: sends a transfer at most once and finds out what happened when the answer is lost. On no answer, a timeout, a 429 or a 5xx it sends again with the same `unique_reference` (up to 3 times, with backoff); on a 409 it returns the transfer that already has that reference, or raises `TransferReferenceConflictError` if it is a different payment; when nothing answers and the lookup finds nothing, it raises `TransferOutcomeUnknownError`. Run in the sandbox with the first answer thrown away after Nuvion acted, with both clients: one transfer each, returned to the caller.
- Accounts, account details, counterparties, payment details, FX quotes, transfers (bank, mobile money, stablecoin and book), funding sessions, entities, bank codes and webhook endpoints with their logs, with `all()` to walk every page.
- Webhook verification over the raw body with `hmac.compare_digest`, a timestamp tolerance, and `retrieve_event_record` to act on Nuvion's own record rather than the event body. Tested with real signed sandbox deliveries, and run against live deliveries.
- Amounts must be integers in the smallest unit, anywhere in a request body, and are checked before anything is sent.
- Python 3.9 or later, typed, with a `py.typed` marker.
- Run against the Nuvion sandbox, except the Interac funding session and production.
- MIT licence.

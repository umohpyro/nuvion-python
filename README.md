# Nuvion for Python

> **Status: 0.4.0, on PyPI.** Every call below is unit tested; the calls up to 0.3 have been run against the Nuvion sandbox, with both the sync and the async client, except the Interac funding session and the production environment (see [Not yet tested](#not-yet-tested)). It is an **unofficial** project and is not endorsed by Nuvion. The writes new in 0.4.0 (cards and the rest) are unit tested but were run against the sandbox with the Node SDK, not this one; creating a card funding account and a successful submission for review have not been run at all.

Typed Python client for the Nuvion API, sync and async. It covers the same API as the other Nuvion SDKs, with the conventions of Python developers.

## Package

- **Name:** [`umohpyro-nuvion`](https://pypi.org/project/umohpyro-nuvion/) on PyPI, imported as `nuvion`. PyPI has no scopes, so a bare `nuvion` would imply an official package.
- **Runtime:** Python 3.9 or later. One dependency, [`httpx`](https://www.python-httpx.org), which gives both the synchronous and the asynchronous client. Type hints ship with a `py.typed` marker.
- **Install:** `pip install umohpyro-nuvion`
- **Example:** a [payout desk](https://nuvion-python.umoh.name.ng) you can try with your sandbox key ([source](https://github.com/umohpyro/nuvion-python-example)).

## Use

```python
import os
from nuvion import Nuvion

nuvion = Nuvion(
    api_key=os.environ["NUVION_API_KEY"],  # a secret key; a publishable key is refused before anything is sent
    environment="sandbox",                 # required: "sandbox" or "production"
)

account = nuvion.accounts.get(account_id)["account"]
print(account["currency"], account["balance"]["available"])  # int, smallest unit: 1050 is 10.50

quote = nuvion.fx_quotes.create(
    account_id=account_id, from_currency="GBP", to_currency="EUR", amount_from=1000,
)
print(quote["rate"], quote["amount_to"], quote["quote"]["expires_at"])
```

Each method takes keyword arguments and returns the response's `data` as a `dict`. A list returns one page, with the records under `data` and the cursors under `meta.pagination`; `all()` walks every page:

```python
import time

# Inflows of the last 7 days, newest first, fetched page by page as the loop asks for them.
since = (time.time() - 7 * 86_400) * 1000  # Nuvion times are milliseconds
for inflow in nuvion.transfers.all(type="inflow", limit=100):
    if inflow["created"] < since:
        break
    print(inflow["id"], inflow["amount"], inflow["currency"], inflow["status"])
```

Use the client as a context manager (`with Nuvion(...) as nuvion:`), or call `nuvion.close()` when you are done with it.

### Sending money

Send money with `transfers.send`. It pays at most once and finds out what happened when the answer is lost. Its `unique_reference` is what makes that safe: make one per payment, save it before you send, and never change it for the same payment.

```python
from nuvion import TransferOutcomeUnknownError

reference = f"refund-{order_id}"  # saved with the order before sending

try:
    transfer = nuvion.transfers.send(
        account_id=account_id,
        counterparty_id=counterparty_id,
        payment_detail_id=payment_detail_id,
        amount=250,                    # 2.50 GBP; a float or Decimal is refused before sending
        currency="GBP",
        payment_type="bank-transfer",  # or "momo-transfer", "stablecoin-transfer", "book-transfer", "wallet-transfer"
        narration=f"Refund for order {order_id}",
        unique_reference=reference,
    )
    print(transfer["id"], transfer["status"])  # it may be a transfer that already failed: check status
except TransferOutcomeUnknownError:
    pass  # Nuvion could not be reached. Try again later with the same reference, never a new one.
```

What `send` does:

- **No answer, a timeout, a 429 or a 5xx:** it sends again with the same `unique_reference`, up to 3 times (`attempts=` changes that), with backoff. Nuvion refuses a second transfer with a reference it has seen, so a repeat cannot pay twice. In the sandbox, 4 sends of one reference at the same moment made exactly one transfer, and a send whose first answer was thrown away after Nuvion acted made one transfer and returned it.
- **A 409 for that reference:** it returns the transfer that already has it, when its account, amount, currency and payment type match. If they do not, the reference was reused for a different payment and it raises `TransferReferenceConflictError`, with the existing transfer on `transfer`.
- **Still no answer after the last try:** it looks the reference up and returns the transfer if Nuvion has it. Otherwise it raises `TransferOutcomeUnknownError`.
- **Any other error,** such as insufficient funds, is raised as Nuvion sent it.

`transfers.create` is still there and sends exactly one request, with none of the above.

### Collecting money

```python
session = nuvion.funding_sessions.create(
    account_id=account_id,
    amount=2500,                      # 25.00 GBP
    currency="GBP",
    country_code="GB",
    funding_type="open-banking",
    redirect_url="https://shop.example/return",
    unique_reference=f"order-{order_id}",
    narration=f"Order {order_id}",
)
print(session["checkout_url"])        # send the customer here

# Later, read it back rather than trusting the redirect.
status = nuvion.funding_sessions.get(session["id"])["status"]  # awaiting_user, processing, pending_settlement, settled, failed, expired, cancelled
print(status)
```

The customer comes back to `redirect_url` after paying, and also after pressing Cancel or a failed attempt, so the return page cannot assume the payment went through. Read the session with `funding_sessions.get` and act on its `status`: `settled` is paid, `processing` and `pending_settlement` are still on their way, and `awaiting_user`, `failed`, `expired` and `cancelled` are not paid.

### Child entities

Pass `entity_id` to act for a direct child entity. The SDK sends it where Nuvion reads it: in the query for reads, in the body for writes (including a webhook `delete`).

```python
page = nuvion.transfers.list(entity_id=child_entity_id, limit=10)
print(len(page["data"]), page["meta"]["pagination"]["has_next"])
```

### Async

`AsyncNuvion` has the same methods. Await each call, and walk `all()` with `async for`:

```python
import asyncio
import os
from nuvion import AsyncNuvion


async def main() -> None:
    async with AsyncNuvion(os.environ["NUVION_API_KEY"], "sandbox") as nuvion:
        account = (await nuvion.accounts.get(account_id))["account"]
        print(account["balance"]["available"])
        async for counterparty in nuvion.counterparties.all(limit=100):
            print(counterparty["id"], counterparty.get("nickname"))
            break


asyncio.run(main())
```

### Errors

An API error is a `NuvionApiError` with `status`, Nuvion's `type` (such as `error_transfer_insufficient_funds`), a `message` that names the fields Nuvion objected to, the raw `validations`, and the `request_id` from `x-request-id` to quote to Nuvion support. `is_duplicate` is a 409; `is_outcome_unknown` is a 408, 429 or 5xx, after which Nuvion may or may not have acted. A request that got no answer at all (a network failure or a timeout) is a `NuvionConnectionError`. All of them extend `NuvionError`. Bad options, such as a publishable key or a missing environment, raise `ValueError`; an amount that is not an `int` raises `TypeError`, before anything is sent.

Reads (GET) are retried twice on a network failure, 408, 429 or 5xx, with backoff and jitter, honouring `Retry-After` up to 30 seconds. Writes are sent once. Change this with `max_read_retries`, `retry_delay` (seconds) and `timeout` (seconds, default 30). `api_version` pins an `X-API-Version`; without it Nuvion uses its latest. `http_client` takes your own `httpx.Client` (or `httpx.AsyncClient`), for proxies or custom transports. `nuvion.request(method, path, query=..., body=...)` reaches an endpoint this release does not wrap, with the same auth, errors and retry rules.

### Webhooks

Verify a delivery over the raw body, exactly as received, with the whole secret including `nv_wsk_`. Never verify parsed and re-encoded JSON: Nuvion signs the bytes it sent.

```python
import os
from typing import Mapping

from nuvion import SignatureVerificationError, verify_webhook


def handle_nuvion_webhook(raw_body: bytes, headers: Mapping[str, str]) -> int:
    """Call it from your view with the raw body and the request headers; answer with the status it returns."""
    try:
        event = verify_webhook(raw_body, headers, os.environ["NUVION_WEBHOOK_SECRET"])
    except SignatureVerificationError:
        return 400
    # Deliveries can repeat: skip an x-nuvion-event-id you have already handled.
    # A signature proves who sent the event, not that it is current: act on Nuvion's own record.
    record = nuvion.retrieve_event_record(event)
    print(event["event"], record["id"])
    return 200
```

Pass the body before any JSON parsing: `request.get_data()` in Flask, `await request.body()` in FastAPI, `request.body` in Django, each with `request.headers`. Header names may be in any letter case. Timestamps older or newer than 300 seconds are rejected; change it with `tolerance=seconds`, or `tolerance=None` to skip the check. `verify_signature(raw_body, timestamp, signature, secret)` is the signature check alone, in constant time (`hmac.compare_digest`).

`retrieve_event_record` fetches the transfer for `inflows.*` and `outflows.*`, the session for `funding_sessions.*`, and the account, account details or entity for theirs. On `AsyncNuvion`, await it.

## What it covers

| Area | Methods |
|---|---|
| Accounts | `create`, `get`, `list`, `all`, `update`, `delete`, `statements` |
| Account details | `create`, `get`, `list` |
| Counterparties | `create`, `get`, `list`, `all`, `update`, `deactivate`, `payment_details`, `all_payment_details` |
| Payment details | `create`, `get`, `update` |
| FX quotes | `create`, `get` |
| Transfers | `send`, `create` (bank, mobile money, stablecoin, book), `get`, `list`, `all` |
| Funding sessions | `create`, `get`, `list`, `all`, `update` (Interac) |
| Entities | `get`, `list`, `all`, `create_individual`, `update_individual`, `create_business`, `update_business`, `onboarding_progress`, `submit_for_review` |
| Bank codes | `get(country)` |
| Business categories | `list` |
| Cards | `create_disposable`, `create_virtual`, `creation_fee`, `list`, `all`, `get`, `transactions`, `all_transactions`, `freeze`, `unfreeze`, `reassign`, `delete` |
| Card funding account (beta, sandbox only) | `create`, `update` |
| Requests for information (`rfis`) | `get` `list` `all` `respond` |
| KYC documents (`documents`) | `upload` |
| Webhooks | `create`, `get`, `list`, `all`, `update`, `delete`, `test`, `logs`, `all_logs`, and `verify_webhook`, `verify_signature`, `retrieve_event_record` |

Notes from the sandbox:

- `accounts.get` and `account_details.get` wrap the record: `{"account", "entity", ...}` and `{"account_detail", "entity", "account"}`. `accounts.create` answers `{"account"}` and `account_details.create` answers `{"account_details"}`.
- `accounts.update` answers with the account as it was before the change; `get` it to read the new values.
- A statement pages under `data.pagination`, not `data.meta.pagination`: pass `pagination.next_cursor` as `cursor` for the next page.
- The account details list sends no `next_cursor`, so it has no `all()`. Ask for up to 100 with `limit`, or filter by `account_id`.
- Creating a counterparty is not deduplicated by Nuvion, so it is sent once, like every write.

**Later:** payment intents and refunds, capital.

Creating a card debits a fee and Nuvion does not deduplicate it, so it is sent once. The card lists answer `{ cards, pagination }` and `{ payments, pagination }`, not the usual `data` and `meta`. In the sandbox, the second page of the card list comes back empty, so `all` asks for 100 cards a page: beyond 100, filter by `account_id`. After a failure, list the account's cards before you try again.

### Not yet tested

- **Interac funding sessions.** `funding_sessions.create` has been run with open banking only, and `funding_sessions.update` has only been shown to reach Nuvion (an open banking session is refused with a 422, as documented). Mobile money and crypto sessions use the same call but were not run here.
- **Production.** Everything was run against the sandbox. Production uses the same calls on `https://api.nuvion.co`.

## Develop

```sh
pip install -e ".[dev]"
pytest                                                 # unit tests, sync and async, with a fake transport
mypy                                                   # strict type check of the package
NUVION_API_KEY=<sandbox key> python scripts/smoke.py   # every call against the sandbox
NUVION_API_KEY=<sandbox key> python scripts/readme_examples.py  # type checks and runs the examples in this README
```

The smoke script sends small sandbox transfers, creates an account, counterparties and payment details, and registers a webhook that it deletes at the end. `--entities` also creates and updates two child entities. To receive the deliveries, point a public HTTPS URL at port 8787 (for example `cloudflared tunnel --url http://localhost:8787`) and set `SMOKE_WEBHOOK_URL`. The webhook tests use real sandbox deliveries saved in `tests/fixtures/webhooks.json`. See [CHANGELOG.md](https://github.com/umohpyro/nuvion-python/blob/main/CHANGELOG.md) for changes.

## The rules every Nuvion SDK follows

These come from the [Nuvion docs](https://docs.nuvion.co) and from testing against the sandbox. They keep the SDKs consistent, so what you learn in one carries to the others.

1. **Environment is explicit.** The sandbox host is `https://api.nuvion.dev` and production is `https://api.nuvion.co`. Both use keys that start with `nv_live_`, so the key does not say which one it is for. There is no default environment.
2. **Secret keys only.** Requests send `Authorization: Bearer <secret key>`. A publishable key (`_pk_`) is refused by the API with `401 error_auth_credentials_invalid`, so the SDK rejects it before sending and says why.
3. **Amounts are integers** in the smallest currency unit. `10000` is 100.00 in a two-decimal currency. Never a float.
4. **One response shape.** Responses carry `status`, `message` and `data`. List calls return records under `data.data` and cursors under `data.meta.pagination`, with `limit` from 1 to 100 (default 20).
5. **One error shape.** An API error becomes a typed error holding the HTTP status, `type` (such as `error_transfer_insufficient_funds`), `message`, any `validations`, and the `x-request-id` response header, so a failed call can be traced with Nuvion.
6. **Money never moves twice.** A transfer's `unique_reference` is the only idempotency control: Nuvion makes at most one transfer per reference and answers a repeat with `409 error_duplicate_resource`. `transfers.send` relies on that to send again, with the same reference only, when an answer is lost, and reads the transfer back on a 409. Nothing else that creates money movement is retried, funding sessions included. Reads and rate limit responses may be retried with backoff. Creating counterparties is not deduplicated, so a retry would create a second one.
7. **Child entities.** Pass `entity_id` to act for a direct child: in the query string for reads and in the body for writes.
8. **Versions are optional.** Without an `X-API-Version` header, requests use the latest version (`2026-02-06` today). The SDK lets callers pin one.
9. **Webhooks are verified on the raw body.** Nuvion signs `{timestamp}.{raw body}` with HMAC-SHA256, using the whole secret including its `nv_wsk_` prefix. The digest is lowercase hex in `x-nuvion-event-signature`, with no prefix, and the timestamp is the exact `x-nuvion-event-timestamp` string. Comparison is constant time, and old timestamps are rejected within a tolerance the caller can set. A valid signature proves the sender, not that the event is current, so the SDK also offers a helper to fetch the record before acting.
10. **Nothing secret in logs.** Keys, webhook secrets and card numbers are never logged or put in error messages.
11. **Everything is tested against the sandbox**, and every example in the README is run.

In this SDK, rule 6 is applied to every write: the SDK retries only reads, including reads answered with a rate limit. The key is left out of `repr()`, error messages and logs, and a key or API version with spaces or line breaks is refused so neither can add a header. An amount anywhere in a request body, nested ones included, must be an `int` (not a `bool`, `float` or `Decimal`). Requests do not follow redirects.

## Other Nuvion SDKs and tools

| SDK | Language | Package |
|---|---|---|
| [`nuvion-node`](https://github.com/umohpyro/nuvion-node) | TypeScript and JavaScript (Node.js) | [`@umohpyro/nuvion`](https://www.npmjs.com/package/@umohpyro/nuvion) on npm: `npm install @umohpyro/nuvion` |
| [`nuvion-php`](https://github.com/umohpyro/nuvion-php) | PHP | [`umohpyro/nuvion`](https://packagist.org/packages/umohpyro/nuvion) on Packagist: `composer require umohpyro/nuvion` |
| [`nuvion-go`](https://github.com/umohpyro/nuvion-go) | Go | [`nuvion-go`](https://pkg.go.dev/github.com/umohpyro/nuvion-go): `go get github.com/umohpyro/nuvion-go`, with a [live example](https://nuvion-go.umoh.name.ng) |
| [`nuvion-rust`](https://github.com/umohpyro/nuvion-rust) | Rust | [`nuvion-unofficial`](https://crates.io/crates/nuvion-unofficial) on crates.io: `cargo add nuvion-unofficial`, with a [live example](https://nuvion-rust.umoh.name.ng) |

Using Laravel? [`umohpyro/nuvion-laravel`](https://github.com/umohpyro/nuvion-laravel) builds open banking and bank transfer payments with verified webhooks on the PHP SDK: `composer require umohpyro/nuvion-laravel`.

Also: the [corridor tester](https://corridors.umoh.name.ng), which runs each rail in the sandbox and shows every request and response, and the [Nuvion documentation](https://docs.nuvion.co).

## Plan

- [x] Write the typed client core: auth, environments, errors, request IDs, pagination, retries for reads
- [x] First release endpoints, each checked against the sandbox (Interac still to run)
- [x] Webhook verification, with tests built from real signed events
- [x] README examples that run, and a changelog
- [x] Publish version 0.1.0

## Disclaimer

This is an independent project and not an official Nuvion product. Versions before 1.0 may change. Try it in the sandbox before you use it with production money. It is released under the [MIT licence](https://github.com/umohpyro/nuvion-python/blob/main/LICENSE).

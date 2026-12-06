# Nuvion for Python

> **Status: not built yet.** This repository holds the plan and the rules. There is no installable package. It is an **unofficial** project and is not endorsed by Nuvion.

Python client for the Nuvion API. It covers the same API as the other Nuvion SDKs, with the conventions of Python developers.

## Package

- **Name:** `umohpyro-nuvion` on PyPI, imported as `nuvion`. PyPI has no scopes, so a bare `nuvion` would imply an official package: ask Nuvion before claiming it
- **Runtime:** Python 3.9 or later. One dependency, `httpx`, which gives both a synchronous and an asynchronous client.
- **Install (once published):** `pip install umohpyro-nuvion`

## What it will look like

A sketch of the shape, **not working code yet**:

```python
import os
from nuvion import Nuvion

nuvion = Nuvion(
    api_key=os.environ["NUVION_API_KEY"],   # a secret key
    environment="sandbox",                  # required: "sandbox" or "production"
)

quote = nuvion.fx_quotes.create(
    account_id=account_id, from_currency="GBP", to_currency="EUR", amount_from=1000,
)
```

- Ships an `AsyncNuvion` client with the same methods, and type hints with a `py.typed` marker.
- Amounts are `int`. A `float` or `Decimal` amount raises before anything is sent.
- Webhook verification uses `hmac.compare_digest` and takes the raw body as `bytes`. It works inside Flask, FastAPI and Django views.

## What it will cover

**First release** (the calls the corridor tester and the example apps already make against the sandbox, plus a few more from the reference):

| Area | Endpoints |
|---|---|
| Accounts | create, get, list, update, statements |
| Account details | create, list, get |
| Counterparties | create, get, list, update |
| Payment details | create, get, update |
| FX quotes | create, get |
| Transfers | create (bank, mobile money, stablecoin, book), get, list |
| Funding sessions | create, get, list, update |
| Entities | get, list, create and update (individual and business) |
| Bank codes | get by country |
| Webhooks | create, list, get, update, delete, logs, signature verification |

Entity updates and the Interac funding session update are documented but have not been exercised in the sandbox, so they ship as untested until they are.

**Later:** cards, payment intents and refunds, capital, business categories.

## The rules every Nuvion SDK follows

These come from the [Nuvion docs](https://docs.nuvion.co) and from testing against the sandbox. They keep the SDKs consistent, so what you learn in one carries to the others.

1. **Environment is explicit.** The sandbox host is `https://api.nuvion.dev` and production is `https://api.nuvion.co`. Both use keys that start with `nv_live_`, so the key does not say which one it is for. There is no default environment.
2. **Secret keys only.** Requests send `Authorization: Bearer <secret key>`. A publishable key (`_pk_`) is refused by the API with `401 error_auth_credentials_invalid`, so the SDK rejects it before sending and says why.
3. **Amounts are integers** in the smallest currency unit. `10000` is 100.00 in a two-decimal currency. Never a float.
4. **One response shape.** Responses carry `status`, `message` and `data`. List calls return records under `data.data` and cursors under `data.meta.pagination`, with `limit` from 1 to 100 (default 20).
5. **One error shape.** An API error becomes a typed error holding the HTTP status, `type` (such as `error_transfer_insufficient_funds`), `message`, any `validations`, and the `x-request-id` response header, so a failed call can be traced with Nuvion.
6. **Money never moves twice.** The SDK never retries a request that creates a transfer or funding session. Reads and rate limit responses may be retried with backoff. A transfer's `unique_reference` is the only idempotency control, and reusing one returns `409 error_duplicate_resource`. Creating counterparties is not deduplicated, so a retry would create a second one.
7. **Child entities.** Pass `entity_id` to act for a direct child: in the query string for reads and in the body for writes.
8. **Versions are optional.** Without an `X-API-Version` header, requests use the latest version (`2026-02-06` today). The SDK lets callers pin one.
9. **Webhooks are verified on the raw body.** Nuvion signs `{timestamp}.{raw body}` with HMAC-SHA256, using the whole secret including its `nv_wsk_` prefix. The digest is lowercase hex in `x-nuvion-event-signature`, with no prefix, and the timestamp is the exact `x-nuvion-event-timestamp` string. Comparison is constant time, and old timestamps are rejected within a tolerance the caller can set. A valid signature proves the sender, not that the event is current, so the SDK also offers a helper to fetch the record before acting.
10. **Nothing secret in logs.** Keys, webhook secrets and card numbers are never logged or put in error messages.
11. **Everything is tested against the sandbox**, and every example in the README is run.

## Other Nuvion SDKs and tools

| Repository | Language |
|---|---|
| `nuvion-node` | TypeScript |
| `nuvion-php` | PHP |
| `nuvion-go` | Go |
| `nuvion-rust` | Rust |

Also: the [corridor tester](https://corridors.umoh.name.ng), which runs each rail in the sandbox and shows every request and response, and the [Nuvion documentation](https://docs.nuvion.co).

## Plan

- [ ] Write the typed client core: auth, environments, errors, request IDs, pagination, retries for reads
- [ ] First release endpoints, each checked against the sandbox
- [ ] Webhook verification, with tests built from real signed events
- [ ] README examples that run, and a changelog
- [ ] Publish version 0.1.0

## Disclaimer

This is an independent project and not an official Nuvion product. Do not use it with production money until a release says it is ready. The licence will be added with the first release.

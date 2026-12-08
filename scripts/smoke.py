"""
Runs every call of this release against the Nuvion sandbox, through the installed package.

    NUVION_API_KEY=<sandbox secret key> python scripts/smoke.py
    python scripts/smoke.py --entities     also creates and updates two child entities (they stay in the sandbox)

To receive the webhook deliveries themselves, byte for byte, point a public HTTPS URL at a local port and pass it:

    cloudflared tunnel --url http://localhost:8787        (prints https://<name>.trycloudflare.com)
    SMOKE_WEBHOOK_URL=https://<name>.trycloudflare.com python scripts/smoke.py

It sends small sandbox transfers (1.00 GBP by bank, 1.00 GBP by book three times, 100.00 KES by mobile money, 2.00
USDC), opens a funding session, creates one account, counterparties and payment details, and registers a webhook that
it deletes at the end. Two of the book transfers go through transfers.send with the first answer thrown away, once per
client, to show a lost answer is resent and still pays once. The key is read from the environment and never printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Dict, List, Optional

import httpx

from nuvion import (
    AsyncNuvion,
    Nuvion,
    NuvionApiError,
    TransferReferenceConflictError,
    verify_webhook,
)

args = set(sys.argv[1:])
api_key = os.environ.get("NUVION_API_KEY")
if not api_key:
    sys.exit("Set NUVION_API_KEY to a sandbox secret key.")
receiver_url = os.environ.get("SMOKE_WEBHOOK_URL")
received: List[Dict[str, Any]] = []
server: Optional[HTTPServer] = None
if receiver_url:

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            received.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "raw": raw})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", int(os.environ.get("SMOKE_WEBHOOK_PORT", "8787"))), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()

nuvion = Nuvion(api_key, "sandbox")
results: List[bool] = []


def step(name: str, fn: Callable[[], Any]) -> Any:
    try:
        detail = fn()
        results.append(True)
        print(f"ok    {name}" + (f"  ({detail})" if detail else ""))
        return detail
    except Exception as e:  # noqa: BLE001 - every failure is reported, then the run goes on
        results.append(False)
        extra = f" [{e.status} {e.type or ''} request {e.request_id or '-'}]" if isinstance(e, NuvionApiError) else ""
        print(f"FAIL  {name}: {type(e).__name__}: {e}{extra}")
        return None


def expect(cond: Any, what: str) -> None:
    if not cond:
        raise AssertionError(f"expected {what}")


def rejects(fn: Callable[[], Any], status: int, type_: Optional[str] = None) -> str:
    try:
        fn()
    except NuvionApiError as e:
        expect(e.status == status, f"HTTP {status}, got {e.status} {e.type}")
        if type_:
            expect(e.type == type_, f"{type_}, got {e.type}")
        expect(isinstance(e.request_id, str) and e.request_id, "an x-request-id")
        return f"{e.status} {e.type}, request id kept"
    raise AssertionError(f"expected HTTP {status}, but the call succeeded")


def ref(what: str) -> str:
    return f"nuvion-python-smoke-{what}-{uuid.uuid4().hex[:8]}"


def richest(accounts: List[Dict[str, Any]], currency: str) -> Optional[Dict[str, Any]]:
    pool = [a for a in accounts if a["currency"] == currency and a.get("status") == "active"]
    return max(pool, key=lambda a: a["balance"]["available"], default=None)


GB = {"line1": "1 Canada Square", "city": "London", "state_or_province": "London", "postal_code": "E14 5AB", "country": "GB"}
KE = {"line1": "Kenyatta Avenue", "city": "Nairobi", "state_or_province": "Nairobi", "postal_code": "00100", "country": "KE"}
US = {"line1": "1 Main Street", "city": "New York", "state_or_province": "NY", "postal_code": "10001", "country": "US"}


def person(first: str, last: str, address: Dict[str, str]) -> Dict[str, Any]:
    return {
        "type": "individual",
        "nickname": f"{first} {last} (nuvion-python smoke)",
        "profile": {"first_name": first, "last_name": last, "relationship": "vendor", "email": f"{first.lower()}@example.com", "address": address},
    }


class DropFirstPostAnswer(httpx.BaseTransport):
    """Lets the first POST reach Nuvion, then throws its answer away, as a dropped connection would."""

    def __init__(self) -> None:
        self.inner = httpx.HTTPTransport()
        self.dropped = False
        self.posts = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        res = self.inner.handle_request(request)
        if request.method == "POST":
            self.posts += 1
            if not self.dropped:
                self.dropped = True
                res.read()
                res.close()
                raise httpx.ReadError("the answer was thrown away by the smoke script", request=request)
        return res

    def close(self) -> None:
        self.inner.close()


class AsyncDropFirstPostAnswer(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.dropped = False
        self.posts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        res = await self.inner.handle_async_request(request)
        if request.method == "POST":
            self.posts += 1
            if not self.dropped:
                self.dropped = True
                await res.aread()
                await res.aclose()
                raise httpx.ReadError("the answer was thrown away by the smoke script", request=request)
        return res

    async def aclose(self) -> None:
        await self.inner.aclose()


# --- Webhook first, so the deliveries of everything below are logged against it.
webhook: Dict[str, Any] = {}


def create_webhook() -> str:
    webhook.update(
        nuvion.webhooks.create(
            url=receiver_url or "https://nuvion-python-smoke.invalid/hook",
            description="nuvion-python smoke (deleted at the end)",
            expires_in=2_592_000,
            enabled_events={"all": True},
        )
    )
    expect(webhook.get("id") and str(webhook.get("secret", "")).startswith("nv_wsk_"), "an id and an nv_wsk_ secret")
    return str(webhook["id"])


step("webhooks.create", create_webhook)

# --- Entities and accounts
accounts: List[Dict[str, Any]] = []


def all_accounts() -> str:
    accounts.extend(nuvion.accounts.all(limit=50))
    expect(accounts, "accounts")
    return f"{len(accounts)} accounts"


step("entities.list", lambda: f"{len(nuvion.entities.list(limit=5)['data'])} on the first page")
step("accounts.all (every page)", all_accounts)
root_entity_id = accounts[0]["entity_id"] if accounts else ""


def entities_get() -> str:
    e = nuvion.entities.get(root_entity_id)
    expect(e["entity"]["id"] == root_entity_id, "the entity")
    return str(e["entity"]["status"])


def first(iterator: Any, n: int) -> List[Any]:
    out = []
    for x in iterator:
        out.append(x)
        if len(out) == n:
            break
    return out


step("entities.get", entities_get)
step("entities.all (two pages of 1)", lambda: expect(len(first(nuvion.entities.all(limit=1), 2)) == 2, "two entities"))

if "--entities" in args:
    tag = format(int(time.time() * 1000), "x")
    ids: Dict[str, str] = {}

    def create_individual() -> str:
        r = nuvion.entities.create_individual(
            name=f"Smoke Person {tag}",
            person={"first_name": "Smoke", "last_name": f"Person {tag}", "date_of_birth": "1990-01-15", "email": f"smoke.{tag}@example.com",
                    "nationality": "GB", "gender": "f", "phonenumber": "+447700900123"},
        )
        ids["individual"] = (r.get("entity") or {}).get("id") or r.get("id")
        expect(isinstance(ids["individual"], str), "an entity id")
        return ids["individual"]

    def update_individual() -> None:
        nuvion.entities.update_individual(ids["individual"], person={"middle_name": "Updated"})
        expect((nuvion.entities.get(ids["individual"]).get("person") or {}).get("middle_name") == "Updated", "the new middle name")

    def create_business() -> str:
        r = nuvion.entities.create_business(
            name=f"Smoke Business {tag}",
            business={"legal_name": f"Smoke Business {tag} Limited", "industry": "Technology", "email": f"biz.{tag}@example.com", "type": "llc",
                      "description": "A test business made by the nuvion-python smoke script.", "registration_number": f"SMOKE-{tag}",
                      "incorporation_meta": {"year": 2020, "month": 1, "country": "GB", "state": "London"}},
        )
        ids["business"] = (r.get("entity") or {}).get("id") or r.get("id")
        expect(isinstance(ids["business"], str), "an entity id")
        return ids["business"]

    def update_business() -> None:
        nuvion.entities.update_business(ids["business"], business={"trade_name": f"Smoke {tag}"})
        expect((nuvion.entities.get(ids["business"]).get("business") or {}).get("trade_name") == f"Smoke {tag}", "the new trade name")

    step("entities.create_individual", create_individual)
    step("entities.update_individual", update_individual)
    step("entities.create_business", create_business)
    step("entities.update_business", update_business)

gbp = richest(accounts, "GBP") or {}
created: Dict[str, Any] = {}


def accounts_create() -> str:
    created.update(nuvion.accounts.create(type="checking", currency="GBP", display_name=f"nuvion-python smoke {int(time.time())}")["account"])
    expect(created.get("id") and created.get("nuvion_ban"), "an account with a nuvion_ban")
    return str(created["id"])


def accounts_get() -> str:
    a = nuvion.accounts.get(gbp["id"])["account"]
    expect(a["id"] == gbp["id"] and type(a["balance"]["available"]) is int, "the account and an integer balance")
    return f"balance {a['balance']['available']}"


def accounts_update() -> None:
    name = f"{created['display_name']} renamed"
    nuvion.accounts.update(created["id"], display_name=name)
    expect(nuvion.accounts.get(created["id"])["account"]["display_name"] == name, "the new name")


def statements() -> str:
    now = datetime.now(timezone.utc)
    s = nuvion.accounts.statements(gbp["id"], year=now.year, month=now.month, limit=5, include_pending=True)
    expect(s["account_id"] == gbp["id"] and isinstance(s["transactions"], list) and s["pagination"], "a statement")
    return f"{len(s['transactions'])} transactions, has_next {s['pagination']['has_next']}"


step("accounts.list", lambda: expect(len(nuvion.accounts.list(limit=2)["data"]) == 2, "a page of two"))
step("accounts.create", accounts_create)
step("accounts.get", accounts_get)
step("accounts.update", accounts_update)
step("accounts.statements", statements)


def details_list_get() -> str:
    page = nuvion.account_details.list(limit=5)
    expect(page["data"], "account details")
    expect(nuvion.account_details.get(page["data"][0]["id"])["account_detail"]["id"] == page["data"][0]["id"], "the same record from get")
    return "and get"


def details_create() -> str:
    d = nuvion.account_details.create(account_id=created["id"])
    rec = d.get("account_details") or d
    expect(rec["id"] and rec["account_id"] == created["id"], "details for the new account")
    return str(rec["status"])


step("account_details.list", details_list_get)
step("account_details.create", details_create)


def bank_codes() -> str:
    banks = nuvion.bank_codes.get("NG")
    expect(isinstance(banks, list) and banks[0].get("bank_name"), "a list of banks")
    return f"{len(banks)} banks in NG"


quote: Dict[str, Any] = {}


def fx_create() -> str:
    quote.update(nuvion.fx_quotes.create(from_currency="GBP", to_currency="EUR", amount_from=1000, account_id=gbp["id"]))
    expect(quote["id"] and type(quote["amount_to"]) is int, "a quote")
    return f"rate {quote['rate']}"


step("bank_codes.get", bank_codes)
step("fx_quotes.create", fx_create)
step("fx_quotes.get", lambda: expect(nuvion.fx_quotes.get(quote["id"])["id"] == quote["id"], "the quote"))

# --- Counterparties and payment details
jane: Dict[str, Any] = {}
jane_bank: Dict[str, Any] = {}


def cp_create() -> str:
    jane.update(nuvion.counterparties.create(**person("Jane", "Smith", GB)))
    return str(jane["id"])


def cp_update() -> None:
    nuvion.counterparties.update(jane["id"], nickname="Jane Smith (renamed by smoke)")
    expect(nuvion.counterparties.get(jane["id"])["nickname"] == "Jane Smith (renamed by smoke)", "the new nickname")


def pd_create() -> str:
    jane_bank.update(
        nuvion.payment_details.create(
            payment_method="bank-transfer", currency="GBP", account_holder_name="Jane Smith", counterparty_id=jane["id"],
            country="GB", sort_code="200000", account_number="55779911", bank_name="Barclays",
        )
    )
    return str(jane_bank["id"])


def pd_update() -> None:
    nuvion.payment_details.update(jane_bank["id"], account_holder_name="Jane A Smith")
    expect(nuvion.payment_details.get(jane_bank["id"])["account_holder_name"] == "Jane A Smith", "the new holder name")


step("counterparties.create", cp_create)
step("counterparties.get", lambda: expect(nuvion.counterparties.get(jane["id"])["id"] == jane["id"], "the counterparty"))
step("counterparties.update", cp_update)
step(
    "counterparties.list and all",
    lambda: expect(len(nuvion.counterparties.list(limit=1)["data"]) == 1 and len(first(nuvion.counterparties.all(limit=1), 2)) == 2, "a page, then two"),
)
step("payment_details.create", pd_create)
step("payment_details.get", lambda: expect(nuvion.payment_details.get(jane_bank["id"])["id"] == jane_bank["id"], "the payment detail"))
step("payment_details.update", pd_update)

# --- Transfers, one per rail
sent: List[Dict[str, Any]] = []


def send(label: str, source: Optional[Dict[str, Any]], currency: str, counterparty: Any, detail: Any, payment_type: str, amount: int) -> None:
    def go() -> str:
        expect(source and source["balance"]["available"] >= amount * 2, f"a {currency} account with enough balance")
        t = nuvion.transfers.create(
            account_id=source["id"], counterparty_id=counterparty, payment_detail_id=detail, amount=amount, currency=currency,  # type: ignore[index]
            payment_type=payment_type, narration=f"nuvion-python smoke {label}", unique_reference=ref(label),
        )
        expect(t["id"] and t["unique_reference"], "a transfer")
        sent.append(t)
        return f"{t['id']} {t['status']}"

    step(f"transfers.create ({label})", go)


send("bank", gbp, "GBP", jane.get("id"), jane_bank.get("id"), "bank-transfer", 100)

parties: Dict[str, Dict[str, Any]] = {}


def momo_party() -> None:
    parties["amani"] = nuvion.counterparties.create(**person("Amani", "Joseph", KE))
    parties["amani_momo"] = nuvion.payment_details.create(
        payment_method="momo-transfer", currency="KES", account_holder_name="Amani Joseph", counterparty_id=parties["amani"]["id"],
        country="KE", scheme="mpesa", phone_number="+254712345678",
    )


def wallet_party() -> None:
    parties["alex"] = nuvion.counterparties.create(**person("Alex", "Johnson", US))
    parties["alex_wallet"] = nuvion.payment_details.create(
        payment_method="stablecoin-transfer", currency="USC", account_holder_name="Alex Johnson", counterparty_id=parties["alex"]["id"],
        blockchain_network="ETH_MAINNET", wallet_address="0x1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b",
    )


# Into another GBP account of the same entity, so the account made above stays empty and can be deleted.
book_target = max(
    (a for a in accounts if a["currency"] == "GBP" and a["id"] != gbp.get("id") and a.get("nuvion_ban")),
    key=lambda a: a["balance"]["available"],
    default={},
)


def book_party() -> None:
    parties["self"] = nuvion.counterparties.create(
        type="business", nickname="nuvion-python smoke account",
        profile={"legal_name": "nuvion-python smoke", "relationship": "supplier", "email": "smoke@example.com", "registered_address": GB},
    )
    parties["self_book"] = nuvion.payment_details.create(
        payment_method="book-transfer", currency="GBP", account_holder_name="nuvion-python smoke", counterparty_id=parties["self"]["id"],
        account_number=book_target["nuvion_ban"],
    )


step("counterparty and momo payment detail", momo_party)
send("mobile money", richest(accounts, "KES"), "KES", parties.get("amani", {}).get("id"), parties.get("amani_momo", {}).get("id"), "momo-transfer", 10000)
step("counterparty and wallet payment detail", wallet_party)
send("stablecoin", richest(accounts, "USC"), "USC", parties.get("alex", {}).get("id"), parties.get("alex_wallet", {}).get("id"), "stablecoin-transfer", 200)
step("counterparty and book payment detail", book_party)
send("book", gbp, "GBP", parties.get("self", {}).get("id"), parties.get("self_book", {}).get("id"), "book-transfer", 100)


def book_params(label: str) -> Dict[str, Any]:
    return {
        "account_id": gbp.get("id"), "counterparty_id": parties.get("self", {}).get("id"),
        "payment_detail_id": parties.get("self_book", {}).get("id"), "amount": 100, "currency": "GBP",
        "payment_type": "book-transfer", "narration": f"nuvion-python smoke {label}", "unique_reference": ref(label),
    }


send_params = book_params("send")


def send_lost_answer() -> str:
    transport = DropFirstPostAnswer()
    with Nuvion(api_key, "sandbox", retry_delay=1, http_client=httpx.Client(transport=transport)) as n:  # type: ignore[arg-type]
        t = n.transfers.send(**send_params)
    expect(transport.dropped and transport.posts == 2, "a first answer thrown away, then a resend")
    matches = nuvion.transfers.list(unique_reference=send_params["unique_reference"], limit=10)["data"]
    expect(len(matches) == 1 and matches[0]["id"] == t["id"], "exactly one transfer for the reference, the one returned")
    return f"{t['id']} {t['status']}, one transfer after a lost answer"


def send_conflict() -> str:
    try:
        nuvion.transfers.send(**{**send_params, "amount": 200})
    except TransferReferenceConflictError as e:
        expect(e.transfer["amount"] == 100, "the existing transfer on the error")
        return "the reference already pays 1.00 GBP"
    raise AssertionError("a reused reference was accepted")


step("transfers.send (book, first answer lost)", send_lost_answer)
step("transfers.send with that reference for another amount", send_conflict)


def duplicate() -> str:
    expect(sent, "a transfer to repeat")
    return rejects(
        lambda: nuvion.transfers.create(
            account_id=gbp["id"], counterparty_id=jane["id"], payment_detail_id=jane_bank["id"], amount=100, currency="GBP",
            payment_type="bank-transfer", narration="nuvion-python smoke duplicate", unique_reference=sent[0]["unique_reference"],
        ),
        409,
        "error_duplicate_resource",
    )


def refused() -> str:
    try:
        nuvion.transfers.create(account_id=gbp["id"], amount=100, currency="GBP", payment_type="bank-transfer", narration="x", unique_reference=ref("invalid"))
    except NuvionApiError as e:
        expect(400 <= e.status < 500, "a 4xx")
        expect(e.validations and "(" in e.message, "validations named in the message")
        return f"{e.status} {e.type}: {e.message}"
    raise AssertionError("the incomplete transfer was accepted")


def transfers_get() -> str:
    for t in sent:
        expect(nuvion.transfers.get(t["id"])["id"] == t["id"], f"transfer {t['id']}")
    return f"{len(sent)} read back"


step("transfers.create twice with one unique_reference", duplicate)
step("transfers.create refused with validations", refused)
step("transfers.get", transfers_get)
step(
    "transfers.list by unique_reference",
    lambda: expect(nuvion.transfers.list(unique_reference=sent[0]["unique_reference"], limit=1)["data"][0]["id"] == sent[0]["id"], "the transfer"),
)
step("transfers.all (two pages of 1)", lambda: expect(len(first(nuvion.transfers.all(limit=1, type="outflow"), 2)) == 2, "two transfers"))

# --- Funding sessions
session: Dict[str, Any] = {}


def session_create() -> str:
    session.update(
        nuvion.funding_sessions.create(
            account_id=gbp["id"], amount=10000, currency="GBP", country_code="GB", funding_type="open-banking",
            redirect_url="https://example.com/paid", unique_reference=ref("session"), narration="nuvion-python smoke",
        )
    )
    expect(session.get("id") and session.get("checkout_url"), "a session with a checkout_url")
    return str(session["status"])


def session_update() -> str:
    try:
        nuvion.funding_sessions.update(session["id"])
    except NuvionApiError as e:
        expect(400 <= e.status < 500, "a 4xx")
        return f"{e.status} {e.type}"
    return "accepted"


step("funding_sessions.create (open banking)", session_create)
step("funding_sessions.get", lambda: expect(nuvion.funding_sessions.get(session["id"])["id"] == session["id"], "the session"))
step(
    "funding_sessions.list and all",
    lambda: expect(len(nuvion.funding_sessions.list(limit=1)["data"]) == 1 and len(first(nuvion.funding_sessions.all(limit=1), 2)) == 2, "two sessions"),
)
step("funding_sessions.update reaches Nuvion (an open-banking session is refused)", session_update)


# --- Errors before and at the API
def publishable() -> str:
    try:
        Nuvion("nv_live_pk_abc", "sandbox")
    except ValueError as e:
        return str(e)
    raise AssertionError("accepted a publishable key")


step("a publishable key is refused before sending", publishable)
step(
    "a wrong key is a 401 with a request id",
    lambda: rejects(lambda: Nuvion("nv_live_not_a_real_key", "sandbox").accounts.list(), 401, "error_auth_credentials_invalid"),
)
step("an unknown transfer is a 404", lambda: rejects(lambda: nuvion.transfers.get("01HXYZ0000ABCDEFGHJKMNPQRS"), 404))


# --- The async client, over the same sandbox
async def async_run() -> None:
    async with AsyncNuvion(api_key, "sandbox") as a:  # type: ignore[arg-type]

        async def astep(name: str, coro: Any) -> None:
            try:
                detail = await coro
                results.append(True)
                print(f"ok    {name}" + (f"  ({detail})" if detail else ""))
            except Exception as e:  # noqa: BLE001
                results.append(False)
                print(f"FAIL  {name}: {type(e).__name__}: {e}")

        async def walk() -> str:
            seen = [x async for x in a.accounts.all(limit=50)]
            ids = {x["id"] for x in seen}
            expect(gbp["id"] in ids and created.get("id") in ids, "the accounts the sync client saw and made")
            return f"{len(seen)} accounts"

        async def get() -> str:
            acc = (await a.accounts.get(gbp["id"]))["account"]
            expect(acc["id"] == gbp["id"], "the account")
            return f"balance {acc['balance']['available']}"

        async def lost() -> str:
            params = book_params("async-send")
            transport = AsyncDropFirstPostAnswer()
            async with AsyncNuvion(api_key, "sandbox", retry_delay=1, http_client=httpx.AsyncClient(transport=transport)) as n:  # type: ignore[arg-type]
                t = await n.transfers.send(**params)
            expect(transport.dropped and transport.posts == 2, "a first answer thrown away, then a resend")
            matches = (await a.transfers.list(unique_reference=params["unique_reference"], limit=10))["data"]
            expect(len(matches) == 1 and matches[0]["id"] == t["id"], "exactly one transfer for the reference")
            expect((await a.transfers.get(t["id"]))["id"] == t["id"], "the transfer from get")
            return f"{t['id']} {t['status']}, one transfer after a lost answer"

        async def pages() -> None:
            got = []
            async for t in a.transfers.all(limit=1, type="outflow"):
                got.append(t)
                if len(got) == 2:
                    break
            expect(len(got) == 2, "two transfers")

        async def wrong_key() -> str:
            async with AsyncNuvion("nv_live_not_a_real_key", "sandbox") as bad:
                try:
                    await bad.accounts.list()
                except NuvionApiError as e:
                    expect(e.status == 401 and e.request_id, "a 401 with a request id")
                    return f"{e.status} {e.type}"
            raise AssertionError("a wrong key was accepted")

        await astep("async accounts.all", walk())
        await astep("async accounts.get", get())
        await astep("async transfers.send (book, first answer lost) and get", lost())
        await astep("async transfers.all (two pages of 1)", pages())
        await astep("async webhooks.get", _expect_async(a.webhooks.get(webhook["id"]), lambda w: w["id"] == webhook["id"]))
        await astep("async: a wrong key is a 401", wrong_key())


async def _expect_async(coro: Any, check: Callable[[Any], bool]) -> None:
    expect(check(await coro), "the record")


asyncio.run(async_run())


# --- Webhook management, a test delivery, and the signed deliveries
def webhooks_manage() -> None:
    expect(nuvion.webhooks.get(webhook["id"])["id"] == webhook["id"], "the webhook")
    expect(len(nuvion.webhooks.list(limit=1)["data"]) == 1, "a page")
    expect(any(w["id"] == webhook["id"] for w in nuvion.webhooks.all(limit=50)), "the webhook in all()")
    nuvion.webhooks.update(webhook["id"], description="nuvion-python smoke (updated)")
    expect(nuvion.webhooks.get(webhook["id"])["description"] == "nuvion-python smoke (updated)", "the new description")


def test_delivery() -> None:
    # Not part of the SDK's surface: request() reaches any endpoint.
    log = nuvion.request("POST", "/webhook-tests", body={"entity_webhook_id": webhook["id"], "event_group": "inflows", "event_name": "completed"})
    expect((log.get("request") or {}).get("headers"), "a delivery log")


def logs() -> str:
    every = list(nuvion.webhooks.all_logs(entity_webhook_id=webhook["id"], limit=100))
    expect(len(nuvion.webhooks.logs(entity_webhook_id=webhook["id"], limit=1)["data"]) == 1, "a page of logs")
    # The log holds the body as parsed JSON. For the test delivery, compact JSON gives the signed string again; for
    # other events it may not, which is why a receiver must verify the raw body.
    test = next((x for x in every if ((x["request"].get("body") or {}).get("data") or {}).get("webhook_id") == webhook["id"]), None)
    expect(test, "the test delivery in the log")
    raw = json.dumps(test["request"]["body"], separators=(",", ":"), ensure_ascii=False)  # type: ignore[index]
    verify_webhook(raw, test["request"]["headers"], webhook["secret"], tolerance=None)  # type: ignore[index]
    return f"{len(every)} deliveries logged, the test delivery verifies"


step("webhooks.get, list, all, update", webhooks_manage)
step("a test delivery", test_delivery)
step("webhooks.logs and all_logs", logs)

if receiver_url:

    def has(event: str) -> bool:
        return any(r["headers"].get("x-nuvion-event-signature") and f'"{event}"'.encode() in r["raw"] for r in received)

    def raw_deliveries() -> str:
        # Transfer events follow within a minute or two; wait for them.
        for _ in range(36):
            if has("outflows.completed") and has("inflows.completed"):
                break
            time.sleep(5)
        signed = [r for r in received if r["headers"].get("x-nuvion-event-signature")]
        expect(signed, "deliveries at the receiver")
        events = []
        for r in signed:
            events.append(verify_webhook(r["raw"], r["headers"], webhook["secret"], tolerance=600)["event"])
        return f"{len(signed)} verified: " + ", ".join(sorted(set(events)))

    def retrieve() -> str:
        bodies = [json.loads(r["raw"]) for r in received]
        real = [b for b in bodies if not (b.get("data") or {}).get("webhook_id")]
        event = next((b for b in real if b["event"].startswith("outflows.")), None) or next((b for b in real if b["event"].startswith("accounts.")), None)
        expect(event, "a real event among the deliveries")
        record = nuvion.retrieve_event_record(event)  # type: ignore[arg-type]
        want = event["data"]["account"]["id"] if event["event"].startswith("accounts.") else event["data"]["id"]  # type: ignore[index]
        expect(((record.get("account") or {}).get("id") or record.get("id")) == want, "the same record")
        return str(event["event"])  # type: ignore[index]

    step("raw deliveries verified as received", raw_deliveries)
    step("retrieve_event_record on a real event", retrieve)


# --- Clean up
def webhooks_delete() -> None:
    nuvion.webhooks.delete(webhook["id"])
    rejects(lambda: nuvion.webhooks.get(webhook["id"]), 404)


step("webhooks.delete", webhooks_delete)
if created:
    try:  # not in this release's surface; the smoke account would otherwise pile up
        nuvion.request("DELETE", f"/accounts/{created['id']}")
    except Exception as e:  # noqa: BLE001
        print(f"note: the smoke account was not deleted ({e})")

nuvion.close()
if server:
    server.shutdown()
failed = results.count(False)
print(f"\n{len(results) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)

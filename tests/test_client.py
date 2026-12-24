import json
import logging
import math
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

import nuvion
from nuvion import (
    AsyncNuvion,
    Nuvion,
    NuvionApiError,
    NuvionConnectionError,
    NuvionError,
    TransferOutcomeUnknownError,
    TransferReferenceConflictError,
)

from .conftest import KEY, Fake, err, ok, page

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "webhooks.json").read_text("utf-8"))


@pytest.mark.parametrize("cls", [Nuvion, AsyncNuvion])
def test_the_key_and_the_environment_are_required_with_no_default(cls):
    with pytest.raises(TypeError):
        cls(KEY)  # no environment: there is no default
    for env in ["staging", "Sandbox", "", None, "__class__"]:
        with pytest.raises(ValueError, match="environment is required"):
            cls(KEY, env)
    for key in ["", None, 123]:
        with pytest.raises(ValueError, match="api_key is required"):
            cls(key, "sandbox")


@pytest.mark.parametrize("cls", [Nuvion, AsyncNuvion])
def test_a_publishable_key_is_refused_before_anything_is_sent_and_the_message_holds_no_key(cls):
    with pytest.raises(ValueError, match="publishable key") as e:
        cls("nv_live_pk_SECRETPART", "sandbox")
    assert "SECRETPART" not in str(e.value)


def test_a_key_or_version_with_spaces_or_line_breaks_is_refused():
    with pytest.raises(ValueError, match="spaces or line breaks"):
        Nuvion("nv_live_abc\r\nX-Evil: 1", "sandbox")
    with pytest.raises(ValueError, match="api_version"):
        Nuvion(KEY, "sandbox", api_version="2026 02")


def test_the_key_never_shows_in_repr_errors_or_logs(m, caplog):
    f = Fake(err(401, "error_auth_credentials_invalid"), httpx.ConnectError("down"))
    n = m.client(f, max_read_retries=0)
    assert repr(n) == f"{type(n).__name__}(environment='sandbox')"
    assert "TESTKEY" not in repr(n) and "TESTKEY" not in str(n)
    with caplog.at_level(logging.DEBUG):
        for _ in range(2):
            with pytest.raises(NuvionError) as e:
                m.run(lambda: n.accounts.list())
            assert "TESTKEY" not in str(e.value) and "TESTKEY" not in repr(e.value)
            assert "TESTKEY" not in repr(e.value.__cause__)
    assert caplog.records and not any("TESTKEY" in r.getMessage() for r in caplog.records)


def test_each_environment_has_its_own_host(m):
    f = Fake(page())
    m.run(lambda: m.client(f).accounts.list())
    m.run(lambda: m.client(f, environment="production").accounts.list())
    assert [str(c.url.copy_with(path="/", query=None)) for c in f.calls] == ["https://api.nuvion.dev/", "https://api.nuvion.co/"]


def test_a_read_sends_the_key_the_version_and_entity_id_in_the_query_and_returns_data(m):
    f = Fake(ok({"id": "tr_1", "amount": 100}))
    t = m.run(lambda: m.client(f, api_version="2026-02-06").transfers.get("tr/1?x", entity_id="ent_child", include_details=True))
    assert t == {"id": "tr_1", "amount": 100}
    c = f.calls[0]
    assert c.method == "GET"
    assert c.url.raw_path == b"/transfers/tr%2F1%3Fx?entity_id=ent_child&include_details=true"
    assert c.headers["authorization"] == f"Bearer {KEY}"
    assert c.headers["x-api-version"] == "2026-02-06"
    assert c.headers["user-agent"] == f"nuvion-python/{nuvion.VERSION}"
    assert c.body is None


def test_a_write_sends_entity_id_in_the_json_body_and_drops_none_query_values(m):
    f = Fake(ok({"id": "pd_1"}))
    n = m.client(f)
    m.run(lambda: n.payment_details.create(payment_method="bank-transfer", currency="GBP", counterparty_id="cp", entity_id="ent_child"))
    assert f.calls[0].body["entity_id"] == "ent_child"
    assert f.calls[0].headers["content-type"] == "application/json"
    assert "entity_id" not in f.calls[0].url.params
    m.run(lambda: n.transfers.list(type="inflow", cursor=None, limit=None))
    assert f.calls[1].url.query == b"type=inflow"


def test_a_webhook_delete_puts_entity_id_in_the_body(m):
    f = Fake(ok({}))
    n = m.client(f)
    m.run(lambda: n.webhooks.delete("wh_1", entity_id="ent_child"))
    m.run(lambda: n.webhooks.delete("wh_2"))
    assert f.calls[0].body == {"entity_id": "ent_child"} and f.calls[0].url.query == b""
    assert f.calls[1].body is None


def test_an_empty_id_is_refused(m):
    with pytest.raises(ValueError, match="id is required"):
        m.run(lambda: m.client(Fake()).transfers.get(""))


def test_an_amount_that_is_not_an_integer_is_refused_before_sending(m):
    f = Fake()
    n = m.client(f)
    for amount in [10.5, 10.0, "1000", math.nan, 2**60, True, Decimal("10")]:
        with pytest.raises(TypeError, match="integer in the smallest currency unit"):
            m.run(lambda: n.transfers.create(amount=amount, account_id="a"))
    with pytest.raises(TypeError, match="amount_from"):
        m.run(lambda: n.fx_quotes.create(from_currency="GBP", to_currency="EUR", amount_from=12.34))
    with pytest.raises(TypeError, match=r"meta\.fee\.amount must be an integer"):
        m.run(lambda: n.transfers.create(amount=100, meta={"fee": {"amount": 1.5}}))
    with pytest.raises(TypeError, match=r"splits\[1\]\.amount"):
        m.run(lambda: n.transfers.create(amount=100, splits=[{"amount": 1}, {"amount": "2"}]))
    with pytest.raises(TypeError, match="amount"):
        m.run(lambda: n.request("POST", "/anything", body={"amount": 0.5}))
    assert f.calls == []
    m.run(lambda: n.transfers.create(amount=100, meta={"fee": {"amount": None}}, splits=[{"amount": -5}]))
    assert len(f.calls) == 1


def test_an_api_error_keeps_status_type_message_validations_and_the_request_id(m):
    body = {
        "status": "error",
        "message": "Validation failed for one or more fields",
        "type": "error_validation_error",
        "validations": [{"to_currency": {"type": "error_validation_required_field_missing", "message": "The 'to_currency' field is required."}}],
    }
    f = Fake({"status": 422, "body": body, "headers": {"x-request-id": "req_422"}})
    with pytest.raises(NuvionApiError) as e:
        m.run(lambda: m.client(f).fx_quotes.create(from_currency="GBP"))
    assert e.value.status == 422
    assert e.value.type == "error_validation_error"
    assert e.value.request_id == "req_422"
    assert e.value.validations == body["validations"]
    assert e.value.message == str(e.value) == "Validation failed for one or more fields (to_currency: The 'to_currency' field is required.)"
    assert not e.value.is_duplicate and not e.value.is_outcome_unknown


def test_a_409_is_a_duplicate_and_a_body_that_is_not_json_still_gives_an_error(m):
    with pytest.raises(NuvionApiError) as dup:
        m.run(lambda: m.client(Fake({"status": 409, "body": {"type": "error_duplicate_resource", "message": "dup"}})).transfers.create())
    assert dup.value.is_duplicate
    with pytest.raises(NuvionApiError) as html:
        m.run(lambda: m.client(Fake({"status": 502, "body": "<html>bad gateway</html>"}), max_read_retries=0).accounts.list())
    assert html.value.status == 502 and html.value.message == "Nuvion returned HTTP 502." and html.value.is_outcome_unknown
    with pytest.raises(NuvionApiError, match="not JSON"):
        m.run(lambda: m.client(Fake({"status": 200, "body": "OK"})).accounts.list())


def test_a_read_is_retried_on_5xx_429_and_network_failures(m):
    f = Fake({"status": 503}, {"status": 429, "headers": {"retry-after": "0"}}, httpx.ConnectError("fetch failed"), page({"id": "a"}))
    r = m.run(lambda: m.client(f, max_read_retries=3).accounts.list())
    assert r["data"][0]["id"] == "a"
    assert len(f.calls) == 4


def test_a_read_gives_up_after_max_read_retries(m):
    f = Fake({"status": 500})
    with pytest.raises(NuvionApiError) as e:
        m.run(lambda: m.client(f, max_read_retries=1).transfers.get("t"))
    assert e.value.status == 500 and len(f.calls) == 2


def test_retry_after_is_honoured_up_to_30_seconds_and_backoff_has_jitter():
    n = Nuvion(KEY, "sandbox", retry_delay=1)
    assert n._wait(1, "2") == 2
    assert n._wait(1, "120") == 30
    assert n._wait(1, "-5") == 0
    for _ in range(50):
        assert 0.5 <= n._wait(1, None) <= 1
        assert 2 <= n._wait(3, "soon") <= 4  # not a number of seconds: backoff instead


def test_money_never_moves_twice_transfer_and_funding_session_creates_are_sent_once(m):
    for send in [lambda n: n.transfers.create(amount=100), lambda n: n.funding_sessions.create(amount=100)]:
        f5 = Fake({"status": 503})
        with pytest.raises(NuvionApiError) as e:
            m.run(lambda: send(m.client(f5)))
        assert e.value.status == 503 and len(f5.calls) == 1

        f429 = Fake({"status": 429, "headers": {"retry-after": "0"}})
        with pytest.raises(NuvionApiError) as e:
            m.run(lambda: send(m.client(f429)))
        assert e.value.is_outcome_unknown and len(f429.calls) == 1

        net = Fake(httpx.ConnectError("fetch failed"))
        with pytest.raises(NuvionConnectionError, match="look the record up before sending it again"):
            m.run(lambda: send(m.client(net)))
        assert len(net.calls) == 1


def test_other_writes_are_sent_once_too(m):
    f = Fake({"status": 500})
    n = m.client(f)
    for call in [lambda: n.counterparties.create(type="business", profile={}), lambda: n.webhooks.update("w")]:
        with pytest.raises(NuvionApiError):
            m.run(call)
    assert len(f.calls) == 2


def test_a_timeout_is_a_connection_error(m):
    f = Fake(httpx.ReadTimeout("read timed out"))
    with pytest.raises(NuvionConnectionError, match="GET /accounts timed out with no answer from Nuvion.$"):
        m.run(lambda: m.client(f, max_read_retries=0).accounts.list())


def test_all_follows_next_cursor_while_has_next_is_true(m):
    f = Fake(
        page({"id": "a"}, {"id": "b"}, has_next=True, next_cursor="c1"),
        page({"id": "c"}, has_next=True, next_cursor="c2"),
        page({"id": "d"}),
    )
    n = m.client(f)
    seen = m.collect(lambda: n.transfers.all(limit=2, type="inflow"))
    assert [t["id"] for t in seen] == ["a", "b", "c", "d"]
    assert [c.url.params.get("cursor") for c in f.calls] == [None, "c1", "c2"]
    assert all(c.url.params["type"] == "inflow" for c in f.calls)


def test_all_stops_when_has_next_is_true_but_no_cursor_came_and_can_stop_early(m):
    f = Fake(page({"id": "a"}, has_next=True))
    assert [a["id"] for a in m.collect(lambda: m.client(f).accounts.all())] == ["a"]
    assert len(f.calls) == 1
    g = Fake(page({"id": "a"}, {"id": "b"}, has_next=True, next_cursor="c1"))
    assert len(m.collect(lambda: m.client(g).webhooks.all_logs(), stop=1)) == 1
    assert len(g.calls) == 1


def test_every_resource_reaches_its_endpoint(m):
    f = Fake(ok({}))
    n = m.client(f)
    calls = [
        (lambda: n.accounts.create(type="checking", currency="GBP"), "POST", "/accounts"),
        (lambda: n.accounts.update("a", display_name="x"), "PATCH", "/accounts/a"),
        (lambda: n.accounts.statements("a", year=2026, month=12), "GET", "/accounts/a/statements"),
        (lambda: n.account_details.create(account_id="a"), "POST", "/account-details"),
        (lambda: n.account_details.get("d"), "GET", "/account-details/d"),
        (lambda: n.account_details.list(account_id="a"), "GET", "/account-details"),
        (lambda: n.counterparties.get("c"), "GET", "/counterparties/c"),
        (lambda: n.counterparties.update("c", nickname="x"), "PATCH", "/counterparties/c"),
        (lambda: n.payment_details.get("p"), "GET", "/payment-details/p"),
        (lambda: n.payment_details.update("p", account_holder_name="x"), "PATCH", "/payment-details/p"),
        (lambda: n.fx_quotes.get("q"), "GET", "/fx-quotes/q"),
        (lambda: n.funding_sessions.get("s"), "GET", "/funding-sessions/s"),
        (lambda: n.funding_sessions.list(), "GET", "/funding-sessions"),
        (lambda: n.funding_sessions.update("s"), "PATCH", "/funding-sessions/s"),
        (lambda: n.entities.get("e"), "GET", "/entities/e"),
        (lambda: n.entities.list(type="individual"), "GET", "/entities"),
        (lambda: n.entities.create_individual(name="x"), "POST", "/individual-entities"),
        (lambda: n.entities.update_individual("e", name="x"), "PATCH", "/individual-entities/e"),
        (lambda: n.entities.create_business(name="x"), "POST", "/business-entities"),
        (lambda: n.entities.update_business("e", name="x"), "PATCH", "/business-entities/e"),
        (lambda: n.bank_codes.get("NG"), "GET", "/bank-codes/NG"),
        (lambda: n.rfis.list(status="open"), "GET", "/rfis"),
        (lambda: n.rfis.get("r"), "GET", "/rfis/r"),
        (lambda: n.rfis.respond("r", information="x"), "PATCH", "/rfis/r"),
        (lambda: n.documents.upload(key="identity"), "POST", "/documents"),
        (lambda: n.webhooks.create(url="https://x"), "POST", "/entity-webhooks"),
        (lambda: n.webhooks.get("w"), "GET", "/entity-webhooks/w"),
        (lambda: n.webhooks.list(), "GET", "/entity-webhooks"),
        (lambda: n.webhooks.logs(entity_webhook_id="w"), "GET", "/webhook-logs"),
    ]
    for call, method, path in calls:
        m.run(call)
        assert (f.calls[-1].method, f.calls[-1].url.path) == (method, path)
    assert f.calls[13].body is None  # funding_sessions.update with nothing to say sends no body


def test_retrieve_event_record_reads_the_record_the_event_is_about(m):
    body = lambda e: json.loads(next(d for d in FIXTURES["deliveries"] if d["event"] == e)["body"])  # noqa: E731
    f = Fake(ok({"id": "x"}))
    n = m.client(f)
    outflow = body("outflows.completed")
    assert m.run(lambda: n.retrieve_event_record(outflow)) == {"id": "x"}
    assert f.calls[0].url.path == f"/transfers/{outflow['data']['id']}"
    assert f.calls[0].url.params["entity_id"] == outflow["data"]["entity_id"]
    account = body("accounts.created")
    m.run(lambda: n.retrieve_event_record(account))
    assert f.calls[1].url.path == f"/accounts/{account['data']['account']['id']}"
    details = body("account_details.created")
    m.run(lambda: n.retrieve_event_record(details))
    assert f.calls[2].url.path == f"/account-details/{details['data']['account_details']['id']}"
    m.run(lambda: n.retrieve_event_record({"event": "funding_sessions.updated", "data": {"id": "fs_1", "funding_session_id": "fs_1"}}))
    assert f.calls[3].url.path == "/funding-sessions/fs_1"
    m.run(lambda: n.retrieve_event_record({"event": "entities.updated", "data": {"id": "ent_1", "entity_id": "ent_1"}}))
    assert f.calls[4].url.path == "/entities/ent_1" and f.calls[4].url.query == b""
    with pytest.raises(NuvionError, match="test event"):
        m.run(lambda: n.retrieve_event_record({"event": "inflows.completed", "data": {"webhook_id": "w"}}))
    with pytest.raises(NuvionError, match="cannot fetch"):
        m.run(lambda: n.retrieve_event_record({"event": "cards.created", "data": {"id": "c"}}))


def test_the_client_closes_only_an_http_client_it_made():
    with Nuvion(KEY, "sandbox") as n:
        own = n._http
    assert own.is_closed
    mine = httpx.Client()
    with Nuvion(KEY, "sandbox", http_client=mine):
        pass
    assert not mine.is_closed


def test_the_package_is_typed():
    assert (Path(nuvion.__file__).parent / "py.typed").exists()


SEND = {
    "account_id": "acc_1", "counterparty_id": "cp_1", "payment_detail_id": "pd_1", "amount": 100, "currency": "GBP",
    "payment_type": "book-transfer", "narration": "rent", "unique_reference": "order-42",
}
SENT = {"id": "tr_1", "unique_reference": "order-42", "account_id": "acc_1", "amount": 100, "currency": "GBP",
        "payment_type": "book-transfer", "type": "outflow", "status": "pending"}


def test_send_a_plain_success_sends_once(m):
    f = Fake(ok(SENT))
    assert m.run(lambda: m.client(f).transfers.send(**SEND)) == SENT
    assert len(f.calls) == 1


def test_send_a_lost_answer_is_sent_again_with_the_same_reference_and_a_409_returns_the_transfer_it_made(m):
    f = Fake(httpx.ConnectError("socket hang up"), err(409, "error_duplicate_resource"), page(SENT))
    assert m.run(lambda: m.client(f).transfers.send(**SEND)) == SENT
    assert len(f.posts()) == 2
    assert all(c.body["unique_reference"] == "order-42" for c in f.posts())
    assert f.calls[2].url.params["unique_reference"] == "order-42"


def test_send_a_5xx_then_success_sends_twice_and_returns_the_transfer(m):
    f = Fake(err(503), ok(SENT))
    assert m.run(lambda: m.client(f).transfers.send(**SEND)) == SENT
    assert len(f.posts()) == 2


def test_send_no_answer_on_every_attempt_looks_the_reference_up_and_returns_what_it_finds(m):
    f = Fake(err(500), err(502), httpx.ReadTimeout("slow"), page(SENT))
    assert m.run(lambda: m.client(f).transfers.send(**SEND)) == SENT
    assert len(f.posts()) == 3


def test_send_no_answer_and_nothing_found_is_outcome_unknown_never_a_new_reference(m):
    f = Fake(err(500), err(500), page())
    with pytest.raises(TransferOutcomeUnknownError) as e:
        m.run(lambda: m.client(f).transfers.send(attempts=2, **SEND))
    assert e.value.unique_reference == "order-42"
    assert len(f.posts()) == 2


def test_send_a_failed_lookup_after_no_answer_is_still_outcome_unknown(m):
    f = Fake(err(500), httpx.ConnectError("down"))
    with pytest.raises(TransferOutcomeUnknownError):
        m.run(lambda: m.client(f, max_read_retries=0).transfers.send(attempts=1, **SEND))


def test_send_a_reference_already_used_for_a_different_payment_is_a_reference_conflict(m):
    f = Fake(err(409, "error_duplicate_resource"), page({**SENT, "amount": 5000}))
    with pytest.raises(TransferReferenceConflictError) as e:
        m.run(lambda: m.client(f).transfers.send(**SEND))
    assert e.value.transfer["amount"] == 5000
    assert len(f.posts()) == 1


def test_send_a_refusal_is_raised_as_it_came_sent_once_with_no_lookup(m):
    f = Fake(err(400, "error_transfer_insufficient_funds"))
    with pytest.raises(NuvionApiError) as e:
        m.run(lambda: m.client(f).transfers.send(**SEND))
    assert e.value.type == "error_transfer_insufficient_funds" and len(f.calls) == 1


def test_send_a_409_whose_transfer_cannot_be_found_is_raised_as_the_409(m):
    f = Fake(err(409, "error_duplicate_resource"), page())
    with pytest.raises(NuvionApiError) as e:
        m.run(lambda: m.client(f).transfers.send(**SEND))
    assert e.value.is_duplicate


def test_send_the_lookup_ignores_an_inflow_with_the_same_reference_and_passes_entity_id(m):
    f = Fake(err(409), page({**SENT, "type": "inflow"}))
    with pytest.raises(NuvionApiError) as e:
        m.run(lambda: m.client(f).transfers.send(entity_id="ent_9", **SEND))
    assert e.value.is_duplicate
    assert f.calls[1].url.params["entity_id"] == "ent_9"


def test_send_needs_a_unique_reference_and_checks_amounts_before_sending(m):
    f = Fake(ok(SENT))
    n = m.client(f)
    with pytest.raises(ValueError, match="unique_reference is required"):
        m.run(lambda: n.transfers.send(**{**SEND, "unique_reference": ""}))
    with pytest.raises(TypeError, match="integer"):
        m.run(lambda: n.transfers.send(**{**SEND, "amount": 1.5}))
    assert f.calls == []

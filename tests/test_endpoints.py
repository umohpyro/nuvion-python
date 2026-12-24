"""Method, path, query and body: what each call puts on the wire."""

import pytest

from nuvion import NuvionApiError

from .conftest import Fake, Mode, err, ok

TEST = {"entity_webhook_id": "w1", "event_group": "inflows", "event_name": "completed"}

ENDPOINTS = [
    (lambda n: n.cards.create_disposable(account_id="a1"), "POST /disposable-cards", "", {"account_id": "a1"}),
    (lambda n: n.cards.create_virtual(account_id="a1"), "POST /virtual-cards", "", {"account_id": "a1"}),
    (lambda n: n.cards.creation_fee("a1", currency="USD"), "GET /card-creation-fee/a1", "currency=USD", None),
    (lambda n: n.cards.list(account_id="a1"), "GET /cards", "account_id=a1", None),
    (lambda n: n.cards.get("c1", entity_id="e1"), "GET /card-details/c1", "entity_id=e1", None),
    (lambda n: n.cards.transactions("c1"), "GET /card-transactions/c1", "", None),
    (lambda n: n.cards.freeze("c1"), "PATCH /card-details/c1/freeze", "", None),
    (lambda n: n.cards.unfreeze("c1", entity_id="e1"), "PATCH /card-details/c1/unfreeze", "", {"entity_id": "e1"}),
    (lambda n: n.cards.reassign("c1", account_id="a2"), "PATCH /cards/c1/account", "", {"account_id": "a2"}),
    (lambda n: n.cards.delete("c1", entity_id="e1"), "DELETE /card-details/c1", "", {"entity_id": "e1"}),
    (lambda n: n.card_funding_account.create(name="J"), "POST /card-funding-account", "", {"name": "J"}),
    (lambda n: n.card_funding_account.update("a1", name="K"), "PATCH /card-funding-account/a1", "", {"name": "K"}),
    (lambda n: n.accounts.delete("a1"), "DELETE /accounts/a1", "", None),
    (lambda n: n.accounts.delete("a1", entity_id="e1"), "DELETE /accounts/a1", "", {"entity_id": "e1"}),
    (lambda n: n.counterparties.deactivate("p1"), "POST /counterparties/p1/deactivate", "", None),
    (lambda n: n.counterparties.payment_details("p1", currency="GBP"), "GET /counterparties/p1/payment-details", "currency=GBP", None),
    (lambda n: n.entities.onboarding_progress("e1"), "GET /onboarding-progress", "entity_id=e1", None),
    (lambda n: n.entities.submit_for_review("e1"), "POST /onboarding-submissions", "", {"entity_id": "e1"}),
    (lambda n: n.business_categories.list(search="farm"), "GET /business-categories", "search=farm", None),
    (lambda n: n.webhooks.test(**TEST), "POST /webhook-tests", "", TEST),
]


@pytest.mark.parametrize("call,line,query,body", ENDPOINTS, ids=[e[1] for e in ENDPOINTS])
def test_sends_what_nuvion_expects(m: Mode, call, line, query, body) -> None:
    f = Fake()
    n = m.client(f)
    m.run(lambda: call(n))
    sent = f.calls[0]
    assert f"{sent.method} {sent.url.path}" == line
    assert sent.url.query.decode() == query
    assert sent.body == body


def test_a_card_is_never_created_twice_by_a_retry(m: Mode) -> None:
    f = Fake(err(503))
    n = m.client(f)
    with pytest.raises(NuvionApiError):
        m.run(lambda: n.cards.create_virtual(account_id="a1"))
    assert len(f.calls) == 1
    with pytest.raises(ValueError):
        n.entities.submit_for_review("")


@pytest.mark.parametrize("key,make", [("cards", lambda n: n.cards.all()), ("payments", lambda n: n.cards.all_transactions("c1"))])
def test_all_walks_the_card_lists(m: Mode, key, make) -> None:
    f = Fake(
        ok({key: [{"id": "a"}], "pagination": {"has_next": True, "next_cursor": "n2"}}),
        ok({key: [{"id": "b"}], "pagination": {"has_next": False, "next_cursor": None}}),
    )
    n = m.client(f)
    assert [r["id"] for r in m.collect(lambda: make(n))] == ["a", "b"]
    assert f.calls[1].url.params["cursor"] == "n2"


def test_cards_all_asks_for_100_a_page(m: Mode) -> None:
    f = Fake(ok({"cards": [], "pagination": {"has_next": False}}))
    n = m.client(f)
    m.collect(lambda: n.cards.all(account_id="a1"))
    assert f.calls[0].url.params["limit"] == "100"

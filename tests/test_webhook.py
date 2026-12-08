import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from nuvion import SignatureVerificationError, verify_signature, verify_webhook

# Real sandbox deliveries, saved byte for byte to a webhook that was then deleted (see the note in the file).
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "webhooks.json").read_text("utf-8"))
SECRET = FIXTURES["secret"]
DELIVERIES = FIXTURES["deliveries"]
D = next(x for x in DELIVERIES if x["event"] == "outflows.completed")


def at(d):
    return datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()


def headers(d):
    return {"x-nuvion-event-timestamp": d["timestamp"], "x-nuvion-event-signature": d["signature"]}


def test_the_fixtures_hold_real_transfer_and_account_events():
    events = [d["event"] for d in DELIVERIES]
    for e in ["outflows.created", "outflows.completed", "inflows.completed", "accounts.created"]:
        assert e in events


@pytest.mark.parametrize("d", DELIVERIES, ids=[d["event"] for d in DELIVERIES])
def test_a_real_delivery_verifies_as_bytes_and_as_str(d):
    event = verify_webhook(d["body"].encode(), headers(d), SECRET, now=at(d) + 5)
    assert event["event"] == d["event"]
    assert verify_webhook(d["body"], headers(d), SECRET, now=at(d)) == event
    assert verify_webhook(bytearray(d["body"].encode()), headers(d), SECRET, now=at(d)) == event


def test_framework_headers_and_dicts_in_any_letter_case_work():
    h = httpx.Headers({"X-Nuvion-Event-Timestamp": D["timestamp"], "X-Nuvion-Event-Signature": D["signature"]})
    assert verify_webhook(D["body"], h, SECRET, now=at(D))["data"]["amount"] == 100
    mixed = {"X-Nuvion-Event-Timestamp": [D["timestamp"]], "x-nuvion-event-signature": D["signature"]}
    assert verify_webhook(D["body"], mixed, SECRET, now=at(D))["event"] == "outflows.completed"


def test_a_changed_body_is_rejected():
    changed = D["body"].replace('"amount":100', '"amount":900')
    assert changed != D["body"]
    with pytest.raises(SignatureVerificationError):
        verify_webhook(changed, headers(D), SECRET, now=at(D))


def test_re_encoded_json_is_not_the_raw_body():
    with pytest.raises(SignatureVerificationError, match="does not match"):
        verify_webhook(json.dumps(json.loads(D["body"]), indent=2), headers(D), SECRET, now=at(D))
    with pytest.raises(TypeError, match="raw request body"):
        verify_webhook(json.loads(D["body"]), headers(D), SECRET)  # type: ignore[arg-type]


def test_the_whole_secret_is_the_key_without_nv_wsk_it_fails():
    assert verify_signature(D["body"], D["timestamp"], D["signature"], SECRET) is True
    assert verify_signature(D["body"], D["timestamp"], D["signature"], SECRET[len("nv_wsk_"):]) is False
    assert verify_signature(D["body"], D["timestamp"], D["signature"], "") is False


def test_the_timestamp_is_part_of_what_is_signed():
    later = datetime.fromtimestamp(at(D) + 1, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    assert later != D["timestamp"]
    assert verify_signature(D["body"], later, D["signature"], SECRET) is False


def test_a_malformed_or_uppercase_signature_is_false_not_an_exception():
    for s in ["", "abc", D["signature"].upper(), f"sha256={D['signature']}", D["signature"] + "00", "é" * 64]:
        assert verify_signature(D["body"], D["timestamp"], s, SECRET) is False, s


def test_an_old_or_future_event_is_rejected_unless_the_check_is_changed_or_off():
    with pytest.raises(SignatureVerificationError, match="outside the allowed window"):
        verify_webhook(D["body"], headers(D), SECRET, now=at(D) + 301)
    with pytest.raises(SignatureVerificationError, match="outside the allowed window"):
        verify_webhook(D["body"], headers(D), SECRET, now=at(D) - 301)
    assert verify_webhook(D["body"], headers(D), SECRET, now=at(D) + 300)
    assert verify_webhook(D["body"], headers(D), SECRET, now=at(D) + 3000, tolerance=3600)
    assert verify_webhook(D["body"], headers(D), SECRET, tolerance=None)["event"] == "outflows.completed"
    with pytest.raises(SignatureVerificationError, match="outside the allowed window"):
        verify_webhook(D["body"], headers(D), SECRET)  # the real clock: this delivery is long past


def test_missing_headers_are_rejected():
    with pytest.raises(SignatureVerificationError, match="headers are missing"):
        verify_webhook(D["body"], {}, SECRET)
    with pytest.raises(SignatureVerificationError, match="headers are missing"):
        verify_webhook(D["body"], {"x-nuvion-event-timestamp": D["timestamp"]}, SECRET)


def test_a_signed_body_that_is_not_a_json_object_is_rejected():
    for body in ["[1,2]", "not json"]:
        sig = hmac.new(SECRET.encode(), f"{D['timestamp']}.{body}".encode(), hashlib.sha256).hexdigest()
        with pytest.raises(SignatureVerificationError, match="not a JSON object"):
            verify_webhook(body, {"x-nuvion-event-timestamp": D["timestamp"], "x-nuvion-event-signature": sig}, SECRET, tolerance=None)


def test_the_secret_is_not_in_the_error():
    with pytest.raises(SignatureVerificationError) as e:
        verify_webhook(D["body"], {**headers(D), "x-nuvion-event-signature": "0" * 64}, SECRET)
    assert SECRET not in str(e.value) and SECRET not in repr(e.value)

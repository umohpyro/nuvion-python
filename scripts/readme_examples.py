"""
Type checks and runs every ```python example in README.md against the Nuvion sandbox, through the installed package.

    NUVION_API_KEY=<sandbox secret key> python scripts/readme_examples.py

Each example becomes .readme-check/example_N.py: a few lines that define the ids it names (account_id, order_id, ...)
with real sandbox values, then the example as written. mypy checks them all, then each one runs. The transfer example
sends 2.50 GBP in the sandbox. The webhook example is called with a real delivery body, signed again with a throwaway
secret because the original webhook is gone.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from nuvion import Nuvion

api_key = os.environ.get("NUVION_API_KEY")
if not api_key:
    sys.exit("Set NUVION_API_KEY to a sandbox secret key.")
root = Path(__file__).resolve().parent.parent
out = root / ".readme-check"
examples = re.findall(r"```python\n(.*?)```", (root / "README.md").read_text("utf-8"), re.S)

# Real ids for the names the examples use.
with Nuvion(api_key, "sandbox") as nuvion:
    accounts = list(nuvion.accounts.all(limit=100))
    gbp = max((a for a in accounts if a["currency"] == "GBP"), key=lambda a: a["balance"]["available"])
    root_id = gbp["entity_id"]
    child = next((e for e in nuvion.entities.all(limit=100) if e.get("parent_entity") == root_id and e.get("status") == "approved"), None)
    counterparty = nuvion.counterparties.create(
        type="individual", nickname="Jane Smith (nuvion-python readme)",
        profile={"first_name": "Jane", "last_name": "Smith", "relationship": "customer", "email": "jane@example.com",
                 "address": {"line1": "1 Canada Square", "city": "London", "state_or_province": "London", "postal_code": "E14 5AB", "country": "GB"}},
    )
    detail = nuvion.payment_details.create(
        payment_method="bank-transfer", currency="GBP", account_holder_name="Jane Smith", counterparty_id=counterparty["id"],
        country="GB", sort_code="200000", account_number="55779911", bank_name="Barclays",
    )
fixtures = json.loads((root / "tests" / "fixtures" / "webhooks.json").read_text("utf-8"))
delivery = next(d for d in fixtures["deliveries"] if d["event"] == "outflows.completed")


def preamble(code: str) -> str:
    lines = [
        f"account_id = {gbp['id']!r}",
        f"counterparty_id = {counterparty['id']!r}",
        f"payment_detail_id = {detail['id']!r}",
        f"child_entity_id = {(child or {}).get('id', root_id)!r}",
        f"order_id = {uuid.uuid4().hex[:8]!r}",
    ]
    if "Nuvion(" not in code:
        lines += ["import os as __os", "from nuvion import Nuvion as __Nuvion", 'nuvion = __Nuvion(__os.environ["NUVION_API_KEY"], "sandbox")']
    return "\n".join(lines) + "\n\n"


# Calls the handler the way a view would, with a body Nuvion really sent.
HARNESS = f"""

import hashlib as __hashlib, hmac as __hmac
from datetime import datetime as __dt, timezone as __tz
__secret = {"nv_wsk_" + secrets.token_hex(32)!r}
__os.environ["NUVION_WEBHOOK_SECRET"] = __secret
__body = {delivery["body"]!r}.encode()
__ts = __dt.now(__tz.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
__sig = __hmac.new(__secret.encode(), __ts.encode() + b"." + __body, __hashlib.sha256).hexdigest()
__headers = {{"Content-Type": "application/json", "X-Nuvion-Event-Timestamp": __ts, "X-Nuvion-Event-Signature": __sig}}
assert handle_nuvion_webhook(__body, __headers) == 200, "a genuine delivery was refused"
assert handle_nuvion_webhook(__body.replace(b"100", b"900"), __headers) == 400, "a changed delivery was accepted"
print("handler: genuine 200, changed 400")
"""

shutil.rmtree(out, ignore_errors=True)
out.mkdir()
files = []
for i, code in enumerate(examples, 1):
    path = out / f"example_{i}.py"
    harness = HARNESS if "def handle_nuvion_webhook" in code else ""
    path.write_text(preamble(code) + code + harness, "utf-8")
    files.append(path)

print(f"type checking {len(files)} examples", flush=True)
subprocess.run([sys.executable, "-m", "mypy", "--check-untyped-defs", "--no-incremental", *map(str, files)], check=True)

failed = 0
for path in files:
    print(f"\n--- {path.name}", flush=True)
    if subprocess.run([sys.executable, str(path)], cwd=out).returncode != 0:
        failed += 1
        print(f"FAIL {path.name}")
print(f"\n{len(files) - failed} of {len(files)} examples ran")
sys.exit(1 if failed else 0)

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Union

from ._errors import SignatureVerificationError

DEFAULT_TOLERANCE_SECONDS = 300

_HEX64 = re.compile(r"[0-9a-f]{64}")
_ISO = re.compile(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?", re.IGNORECASE)
_UNSET: Any = object()


def verify_webhook(
    raw_body: Union[bytes, str],
    headers: Mapping[str, Any],
    secret: str,
    *,
    tolerance: Optional[float] = _UNSET,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Checks that a webhook came from Nuvion and returns its body as a dict. Nuvion signs ``{timestamp}.{raw body}``
    with HMAC-SHA256, keyed with the whole secret (including ``nv_wsk_``), and sends the lowercase hex digest in
    ``x-nuvion-event-signature``.

    Pass the raw body exactly as received (Flask ``request.get_data()``, FastAPI ``await request.body()``, Django
    ``request.body``), never parsed and re-encoded JSON. ``headers`` is the framework's headers, or a dict in any
    letter case. A valid signature proves who sent the event, not that it is current: fetch the record before acting.

    :param tolerance: how old (or how far ahead) the timestamp may be, in seconds. Default 300. ``None`` skips it.
    :param now: the time to compare with, in seconds since the epoch. Default ``time.time()``.
    :raises SignatureVerificationError:
    """
    if not isinstance(raw_body, (bytes, bytearray, str)):
        raise TypeError("Pass the raw request body (bytes or str), not parsed JSON: the signature covers the exact bytes.")
    timestamp = _header(headers, "x-nuvion-event-timestamp")
    signature = _header(headers, "x-nuvion-event-signature")
    if not timestamp or not signature:
        raise SignatureVerificationError("The Nuvion signature headers are missing.")
    if not verify_signature(raw_body, timestamp, signature, secret):
        raise SignatureVerificationError("The signature does not match: wrong secret, or the body was changed.")

    if tolerance is _UNSET:
        tolerance = DEFAULT_TOLERANCE_SECONDS
    if tolerance is not None:
        sent = _parse_time(timestamp)
        current = time.time() if now is None else now
        if sent is None or abs(current - sent) > tolerance:
            raise SignatureVerificationError("The event timestamp is outside the allowed window.")

    try:
        event = json.loads(raw_body)
    except ValueError:
        event = None
    if not isinstance(event, dict):
        raise SignatureVerificationError("The signed body is not a JSON object.")
    return event


def verify_signature(raw_body: Union[bytes, str], timestamp: str, signature: str, secret: str) -> bool:
    """The signature check alone, in constant time. Use the timestamp header value exactly as received."""
    if not secret or not timestamp or not signature:
        return False
    body = raw_body.encode() if isinstance(raw_body, str) else bytes(raw_body)
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    # A signature that is not 64 lowercase hex characters cannot match.
    if not _HEX64.fullmatch(signature):
        return False
    return hmac.compare_digest(expected, signature)


def _header(headers: Mapping[str, Any], name: str) -> Optional[str]:
    value = headers.get(name)
    if value is None:  # a plain dict in another letter case
        value = next((v for k, v in headers.items() if isinstance(k, str) and k.lower() == name), None)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    return value if isinstance(value, str) and value != "" else None


def _parse_time(value: str) -> Optional[float]:
    """An ISO 8601 time, such as ``2026-12-08T15:40:51.967Z``, in seconds since the epoch. Without an offset, UTC."""
    m = _ISO.fullmatch(value.strip())
    if not m:
        return None
    try:
        base = datetime.strptime(f"{m[1]}T{m[2]}", "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    offset = 0
    if m[4] and m[4].upper() != "Z":
        digits = m[4][1:].replace(":", "")
        offset = (int(digits[:2]) * 3600 + int(digits[2:]) * 60) * (1 if m[4][0] == "+" else -1)
    return base + float(m[3] or 0) - offset

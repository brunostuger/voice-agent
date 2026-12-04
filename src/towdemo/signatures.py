"""Checks that an after-call report really comes from ElevenLabs.

ElevenLabs signs each webhook with a secret that only it and this backend know.
The `ElevenLabs-Signature` header looks like `t=1764720000,v0=3f9a...`:
`t` is when it was sent (Unix seconds) and `v0` is an HMAC-SHA256, in hex, of
`"<t>.<raw body>"`. It's the same scheme as `construct_event` in ElevenLabs'
own Python SDK.
"""

import hashlib
import hmac

MAX_AGE_SECONDS = 30 * 60
"""A report more than 30 minutes away from now is refused, so an old copy can't be replayed."""


class InvalidSignatureError(Exception):
    """The report's signature is missing, malformed, too old or wrong."""


def sign_elevenlabs_payload(raw_body: bytes, secret: str, timestamp: int) -> str:
    """Builds the header value ElevenLabs would send for this body (used by the tests)."""
    return f"t={timestamp},v0={_digest(raw_body, secret, str(timestamp))}"


def verify_elevenlabs_signature(
    raw_body: bytes, header: str | None, secret: str, now: float
) -> None:
    """Raises InvalidSignatureError unless `header` is a valid, recent signature of `raw_body`.

    `now` is passed in (instead of read from the clock here) so the tests can pick any time.
    """
    if not secret:
        raise InvalidSignatureError("no secret to check against")
    if not header:
        raise InvalidSignatureError("missing signature header")

    timestamp, signature = _parse_header(header)
    # Plain digits only, and no longer than a real time: a huge number would crash the
    # subtraction below instead of being refused.
    if not (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 12):
        raise InvalidSignatureError("timestamp is not a whole number of seconds")
    sent_at = int(timestamp)

    if abs(now - sent_at) > MAX_AGE_SECONDS:
        raise InvalidSignatureError("timestamp is more than 30 minutes from now")

    expected = _digest(raw_body, secret, timestamp)
    # compare_digest takes the same time wherever the first difference is,
    # so nobody can work out the signature one character at a time.
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise InvalidSignatureError("signature does not match")


def _parse_header(header: str) -> tuple[str, str]:
    """Splits `t=...,v0=...` into the timestamp and the signature."""
    timestamp = signature = ""
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v0":
            signature = value
    if not timestamp or not signature:
        raise InvalidSignatureError("header is not in the t=...,v0=... format")
    return timestamp, signature


def _digest(raw_body: bytes, secret: str, timestamp: str) -> str:
    message = timestamp.encode() + b"." + raw_body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()

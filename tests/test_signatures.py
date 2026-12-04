"""Tests for the ElevenLabs signature check."""

import hashlib
import hmac

import pytest

from towdemo.signatures import (
    MAX_AGE_SECONDS,
    InvalidSignatureError,
    sign_elevenlabs_payload,
    verify_elevenlabs_signature,
)

SECRET = "test-secret"
BODY = b'{"type":"post_call_transcription","data":{"conversation_id":"conv_1"}}'
NOW = 1_764_720_000


def test_accepts_a_fresh_valid_signature() -> None:
    header = sign_elevenlabs_payload(BODY, SECRET, timestamp=NOW)
    verify_elevenlabs_signature(BODY, header, SECRET, now=NOW + 5)


def test_signs_the_same_way_as_the_elevenlabs_sdk() -> None:
    # The SDK signs the text "<timestamp>.<body>" with HMAC-SHA256 and sends "v0=<hex>".
    expected = hmac.new(
        SECRET.encode("utf-8"), f"{NOW}.{BODY.decode('utf-8')}".encode(), hashlib.sha256
    ).hexdigest()
    assert sign_elevenlabs_payload(BODY, SECRET, timestamp=NOW) == f"t={NOW},v0={expected}"


def test_rejects_a_changed_body() -> None:
    header = sign_elevenlabs_payload(BODY, SECRET, timestamp=NOW)
    with pytest.raises(InvalidSignatureError, match="does not match"):
        verify_elevenlabs_signature(BODY + b" ", header, SECRET, now=NOW)


def test_rejects_the_wrong_secret() -> None:
    header = sign_elevenlabs_payload(BODY, "someone-elses-secret", timestamp=NOW)
    with pytest.raises(InvalidSignatureError, match="does not match"):
        verify_elevenlabs_signature(BODY, header, SECRET, now=NOW)


def test_rejects_an_old_report() -> None:
    header = sign_elevenlabs_payload(BODY, SECRET, timestamp=NOW - MAX_AGE_SECONDS - 1)
    with pytest.raises(InvalidSignatureError, match="30 minutes"):
        verify_elevenlabs_signature(BODY, header, SECRET, now=NOW)


def test_rejects_a_report_from_the_future() -> None:
    header = sign_elevenlabs_payload(BODY, SECRET, timestamp=NOW + MAX_AGE_SECONDS + 1)
    with pytest.raises(InvalidSignatureError, match="30 minutes"):
        verify_elevenlabs_signature(BODY, header, SECRET, now=NOW)


@pytest.mark.parametrize(
    "header",
    [None, "", "nonsense", "t=1764720000", "v0=abc123", "t=soon,v0=abc123", "v0=é,t=1764720000"],
)
def test_rejects_a_missing_or_malformed_header(header: str | None) -> None:
    with pytest.raises(InvalidSignatureError):
        verify_elevenlabs_signature(BODY, header, SECRET, now=NOW)


def test_refuses_to_check_without_a_secret() -> None:
    header = sign_elevenlabs_payload(BODY, "", timestamp=NOW)
    with pytest.raises(InvalidSignatureError, match="no secret"):
        verify_elevenlabs_signature(BODY, header, "", now=NOW)


def test_a_huge_timestamp_is_refused_not_crashed_on() -> None:
    header = f"t={'9' * 400},v0=00"
    with pytest.raises(InvalidSignatureError):
        verify_elevenlabs_signature(BODY, header, SECRET, now=NOW)

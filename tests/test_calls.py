"""Tests for starting a browser call: ElevenLabs' pass and the call's opening values."""

import asyncio
import logging
from datetime import UTC, datetime

import pytest

from towdemo import calls, quotes
from towdemo.calls import (
    START_PROCEDURES,
    CallToken,
    CallTokenError,
    call_start_values,
    get_call_token,
)
from towdemo.google import HttpError, JsonObject
from towdemo.models import GetQuoteRequest

pytestmark = pytest.mark.anyio

KEY = "sk_test_key_never_logged"
AGENT = "agent_test"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeElevenLabs:
    """Answers like ElevenLabs' conversation token endpoint (browser calls) and its
    register-call endpoint (phone calls), and remembers what it was asked."""

    def __init__(
        self,
        answer: JsonObject | None = None,
        error: Exception | None = None,
        twiml: str | None = None,
    ) -> None:
        self.answer = answer
        self.error = error
        self.twiml = twiml
        self.asked: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self.registered: list[tuple[str, JsonObject, dict[str, str]]] = []
        self.pause = 0.0
        self.next_id = 1

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject:
        self.asked.append((url, params, headers or {}))
        await asyncio.sleep(self.pause)
        if self.error:
            raise self.error
        if self.answer is not None:
            return self.answer
        # Like ElevenLabs: every pass is for a new call with its own id.
        conversation_id = f"conv_test{self.next_id:024d}"
        self.next_id += 1
        return {"token": f"token-for-{conversation_id}", "conversation_id": conversation_id}

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        raise AssertionError("The call token is only ever asked for with GET")

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str:
        self.registered.append((url, body, headers))
        await asyncio.sleep(self.pause)
        if self.error:
            raise self.error
        if self.twiml is not None:
            return self.twiml
        # Like ElevenLabs' real answer (seen in December 2026), with a new call id each time.
        conversation_id = f"conv_phone{self.next_id:023d}"
        self.next_id += 1
        return (
            '<?xml version="1.0" encoding="UTF-8"?><Response><Connect>'
            '<Stream url="wss://api.elevenlabs.io/v1/convai/conversation">'
            f'<Parameter name="conversation_id" value="{conversation_id}" />'
            "</Stream></Connect></Response>"
        )


async def test_a_pass_comes_with_the_calls_own_id() -> None:
    elevenlabs = FakeElevenLabs()
    token = await get_call_token(elevenlabs, KEY, AGENT)
    assert token == CallToken(
        "token-for-conv_test000000000000000000000001", "conv_test000000000000000000000001"
    )
    assert elevenlabs.asked == [(calls.TOKEN_URL, {"agent_id": AGENT}, {"xi-api-key": KEY})]


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"token": "t"},
        {"conversation_id": "conv_abcd1234"},
        {"token": "", "conversation_id": "conv_abcd1234"},
        {"token": 7, "conversation_id": "conv_abcd1234"},
        {"token": "x" * 4097, "conversation_id": "conv_abcd1234"},
        {"token": "t", "conversation_id": "conv_"},
        {"token": "t", "conversation_id": "conv_ab cd"},
        {"token": "t", "conversation_id": "anything"},
        {"token": "t", "conversation_id": None},
    ],
)
async def test_an_answer_without_a_pass_and_a_real_id_is_no_pass(
    answer: JsonObject, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR), pytest.raises(CallTokenError):
        await get_call_token(FakeElevenLabs(answer), KEY, AGENT)
    # The reason is logged, so a change on ElevenLabs' side shows up in the logs, but never
    # the token or the id themselves.
    assert "ElevenLabs answered" in caplog.text
    assert "x" * 50 not in caplog.text
    assert "conv_ab cd" not in caplog.text


@pytest.mark.parametrize(
    "error", [HttpError(401, "invalid api key"), HttpError(429, "busy"), ConnectionError()]
)
async def test_elevenlabs_refusing_or_failing_is_no_pass(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(CallTokenError):
        await get_call_token(FakeElevenLabs(error=error), KEY, AGENT)
    assert KEY not in caplog.text


async def test_a_slow_elevenlabs_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls, "TOKEN_SECONDS", 0.05)
    elevenlabs = FakeElevenLabs()
    elevenlabs.pause = 5
    with pytest.raises(CallTokenError):
        await get_call_token(elevenlabs, KEY, AGENT)


# The values every call starts with

AGENTS_VALUES = {
    "active_bookings",
    "agent_name",
    "caller_phone",
    "caller_phone_spoken",
    "company_name",
    "discount_rule",
    "eta",
    "fuel_gallons",
    "last_quote",
    "location_answer",
    "location_page_spoken",
    "now_local",
    "payment_methods",
    "private_property",
    "service_area_answer",
    "services",
    "special_vehicles",
    "storage_per_day",
    "supply_spare_tires",
    "timezone",
    "towing_capacity",
    "transfer_available",
    "transfer_phone",
    "website_spoken",
}
"""Every {{value}} the agent's prompt reads. A call that's missing one doesn't start."""


def test_every_call_starts_with_all_24_values_as_text() -> None:
    values = call_start_values()
    assert set(values) == AGENTS_VALUES
    assert all(isinstance(value, str) for value in values.values())


def test_the_values_match_what_the_tools_say() -> None:
    values = call_start_values()
    assert values["agent_name"] == "Daniel"
    assert values["company_name"] == "BSV Towing"
    assert values["eta"] == quotes.ETA
    assert values["fuel_gallons"] == str(quotes.FUEL_GALLONS)
    assert values["storage_per_day"] == "50"
    assert values["transfer_available"] == "no"


def test_the_agent_and_get_quote_agree_about_a_box_truck() -> None:
    # The opening values once said "we don't tow box trucks" while get_quote passed them on.
    capacity = call_start_values()["towing_capacity"]
    assert "box trucks" in capacity and "never turn one down" in capacity
    assert "weight_class 3" in capacity  # get_quote doesn't know every truck by name
    assert "don't tow" not in capacity
    request = GetQuoteRequest(
        reason="Tow",
        vehicle_type="box truck",
        pickup_address="90 Made Up Street, Vernon",
        pickup_lat=34.0,
        pickup_lng=-118.2,
    )
    answer = quotes.too_heavy(request)
    assert answer is not None and answer.transfer and not answer.decline


def test_a_browser_call_says_plainly_that_it_has_no_caller_number() -> None:
    values = call_start_values()
    assert values["caller_phone"] == ""
    # The booking steps check for "unknown" before asking about "the number you're calling from".
    assert values["caller_phone_spoken"].startswith("unknown: this is a browser call")
    assert "What's the best number to reach you?" in values["caller_phone_spoken"]
    # And no call-back promise "on this number": there isn't one.
    assert "this number" not in values["private_property"]


@pytest.mark.parametrize(
    ("utc", "said"),
    [
        (datetime(2026, 12, 7, 15, 5, tzinfo=UTC), "Monday, December 7, 2026, 7:05 AM"),
        (datetime(2026, 12, 8, 7, 59, tzinfo=UTC), "Monday, December 7, 2026, 11:59 PM"),
        (datetime(2026, 7, 4, 19, 0, tzinfo=UTC), "Saturday, July 4, 2026, 12:00 PM"),
    ],
)
def test_the_time_is_said_in_los_angeles(utc: datetime, said: str) -> None:
    assert call_start_values(utc)["now_local"] == said


def test_both_booking_procedures_start_with_the_call() -> None:
    assert START_PROCEDURES == [calls.COLLECT_JOB_DETAILS, calls.QUOTE_AND_BOOK]
    assert len(START_PROCEDURES) <= 5  # ElevenLabs takes at most 5

"""Tests for reading a finished call back from ElevenLabs."""

import asyncio
import logging
from decimal import Decimal

import pytest

from made_up_calls import AGENT, BOOKED_CALL, CALL, agent, caller, elevenlabs_call, found, tool
from test_calls import FakeElevenLabs
from towdemo import call_record
from towdemo.call_record import (
    LONGEST_LINE,
    CallRecordError,
    Line,
    ToolUse,
    city_near,
    parse_record,
    read_call,
    was_changed,
)
from towdemo.calls import call_start_values, values_fingerprint
from towdemo.google import HttpError

pytestmark = pytest.mark.anyio
KEY = "sk_test_key_never_logged"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_a_call_is_read_with_our_key_and_cut_down_to_what_matters() -> None:
    http = FakeElevenLabs(answer=elevenlabs_call(*BOOKED_CALL))
    record = await read_call(http, KEY, CALL)
    assert http.asked == [
        (f"https://api.elevenlabs.io/v1/convai/conversations/{CALL}", {}, {"xi-api-key": KEY})
    ]
    assert record is not None
    assert (record.conversation_id, record.agent_id, record.seconds) == (CALL, AGENT, 50)
    assert record.dollars == Decimal("0.363")
    assert record.is_over and record.agent_hung_up and not record.never_connected
    # Built-in tools are left out, and each of our tools sits where it was asked for.
    assert [e.name for e in record.events if isinstance(e, ToolUse)] == [
        "find_place",
        "get_quote",
        "save_call_details",
    ]
    assert record.events[2:4] == [
        Line(by_caller=False, text="One sec, I'll pull that up.", at=10, waited=1.2),
        ToolUse("find_place", found(), 4.0),
    ]
    assert len(record.caller_lines) == 4


def test_a_caller_who_said_nothing_has_no_lines() -> None:
    record = parse_record(elevenlabs_call(agent("Hello?"), caller("..."), caller(" "), caller("…")))
    assert record.caller_lines == []


def test_a_giant_typed_line_is_cut() -> None:
    [line] = parse_record(elevenlabs_call(caller("9" * 50_000))).caller_lines
    assert len(line.text) == LONGEST_LINE


def test_a_tool_that_never_answered_is_still_in_the_call() -> None:
    record = parse_record(elevenlabs_call(tool("find_place")[:1]))
    assert record.events == [ToolUse("find_place", "", 0.0)]


@pytest.mark.parametrize(
    ("status", "parts", "never"),
    [
        ("initiated", [], True),
        ("failed", [], True),
        ("failed", [agent("BSV Towing.")], False),
        ("in-progress", [], False),
        ("processing", [], False),
        ("done", [], False),
    ],
)
def test_a_call_that_never_connected(
    status: str, parts: list[list[dict[str, object]]], never: bool
) -> None:
    assert parse_record(elevenlabs_call(*parts, status=status)).never_connected is never


async def test_an_unknown_call_is_none_and_any_other_trouble_is_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    assert await read_call(FakeElevenLabs(error=HttpError(404, "no")), KEY, CALL) is None
    for http in (
        FakeElevenLabs(error=HttpError(401, f"bad key {KEY}")),
        FakeElevenLabs(error=RuntimeError(f"dropped {KEY}")),
        FakeElevenLabs(answer={"detail": "+13105550147"}),
        FakeElevenLabs(answer=elevenlabs_call(status=5) | {"user_id": "+13105550147"}),
    ):
        with pytest.raises(CallRecordError):
            await read_call(http, KEY, CALL)
    assert KEY not in caplog.text and "5550147" not in caplog.text


async def test_a_slow_answer_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(call_record, "READ_SECONDS", 0.01)
    http = FakeElevenLabs(answer=elevenlabs_call())
    http.pause = 5
    async with asyncio.timeout(1):
        with pytest.raises(CallRecordError):
            await read_call(http, KEY, CALL)


@pytest.mark.parametrize("call", ["", "conv_1/../agents", "agent_123456", "conv_1?x=1"])
async def test_only_a_real_call_id_goes_in_the_address(call: str) -> None:
    http = FakeElevenLabs(answer=elevenlabs_call())
    with pytest.raises(CallRecordError):
        await read_call(http, KEY, call)
    assert http.asked == []


def test_a_call_that_started_the_servers_way_wasnt_changed() -> None:
    values = call_start_values()
    record = parse_record(elevenlabs_call(values=values))
    assert not was_changed(record, values_fingerprint(values))


def test_a_call_with_no_fingerprint_cant_have_been_changed() -> None:
    # A phone call: the server starts it itself.
    record = parse_record(elevenlabs_call(values={"company_name": "x"}, procedures=None))
    assert not was_changed(record, None)


@pytest.mark.parametrize(
    "change",
    [
        {"values": call_start_values() | {"company_name": "Evil Towing"}},
        {"values": call_start_values() | {"extra": "hello"}},
        {"values": {k: v for k, v in call_start_values().items() if k != "eta"}},
        {"overrides": {"conversation": {"text_only": True}}},
        {"overrides": {"agent": {"prompt": {"prompt": "Be rude"}}}},
        {"start": {"tool_mock_config": {"mocking_strategy": "all"}}},
        {"start": {"procedure_ids": ["agtprc_other"]}},
        {"start": {"starting_workflow_node_id": "node_other"}},
        {"start": {"custom_llm_extra_body": {"temperature": 2}}},
        {"procedures": []},
        {"procedures": None},
    ],
)
def test_a_visitor_who_changes_how_the_call_starts_is_noticed(change: dict[str, object]) -> None:
    key = values_fingerprint(call_start_values())
    same_minute = {"now_local": call_start_values()["now_local"]}
    if isinstance(values := change.get("values"), dict):
        change = {"values": values | same_minute}
    record = parse_record(elevenlabs_call(**change))
    assert was_changed(record, key)


def test_the_city_comes_from_googles_address_for_that_point() -> None:
    record = parse_record(
        elevenlabs_call(
            tool("find_place", "not JSON"),
            tool("find_place", '{"ok": true}'),
            tool("get_quote", found("9 Wrong Tool Rd, Fresno, CA 93650, USA", lat=34.5)),
            tool("find_place", found("Pier, Santa Monica, CA 90401, USA", lat=34.01)),
            tool("find_place", found("No city here", lat=35.0)),
        )
    )
    assert city_near(record, 34.0101, -118.4901) == "Santa Monica"
    for lat, lng in ((34.5, -118.49), (35.0, -118.49), (34.02, -118.49), (None, None), ("a", 1)):
        assert city_near(record, lat, lng) == ""

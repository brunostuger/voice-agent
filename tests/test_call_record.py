"""Tests for reading a finished call back from ElevenLabs."""

import asyncio
import logging
from decimal import Decimal

import pytest

from made_up_calls import (
    AGENT,
    BOOKED_CALL,
    CALL,
    PRICE,
    Turns,
    agent,
    caller,
    elevenlabs_call,
    found,
    tool,
)
from test_calls import FakeElevenLabs
from test_places import ask
from towdemo import call_record
from towdemo.call_record import (
    LONGEST_LINE,
    MOST_LETTERS,
    CallRecordError,
    Line,
    ToolUse,
    city_near,
    parse_record,
    read_call,
    turned_down,
    was_changed,
)
from towdemo.calls import call_start_values, values_fingerprint
from towdemo.google import HttpError
from towdemo.models import GetQuoteRequest
from towdemo.quotes import refuse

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


def test_pages_of_typed_text_are_cut() -> None:
    typed = [caller("9 " * 2_000) for _ in range(50)]
    lines = parse_record(elevenlabs_call(*typed, agent("Hello?"))).caller_lines
    assert MOST_LETTERS - LONGEST_LINE <= sum(len(line.text) for line in lines) <= MOST_LETTERS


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


# Jobs we don't do


def no_from_the_tool(what: str) -> Turns:
    """The app's own no: get_quote's for an RV, or find_place's for a place outside our area."""
    if what == "an RV":
        rv = refuse(
            GetQuoteRequest.model_validate({"reason": "Tow", "vehicle_type": "rv"} | NOWHERE)
        )
        assert rv is not None
        return tool("get_quote", rv.model_dump_json(exclude_none=True))
    place, _ = ask("pickup", what)
    return tool("find_place", place.model_dump_json(exclude_none=True))


NOWHERE = {"pickup_address": "", "pickup_lat": None, "pickup_lng": None}
GOODBYE = [caller("Oh, okay."), agent("No problem at all. Have a good one.")]


# A park and a whole city outside the county, and a tower outside California.
@pytest.mark.parametrize("what", ["an RV", "Wonder Harbor", "Anaheim", "Cloud Tower"])
def test_a_no_from_a_tool_turns_the_job_down(what: str) -> None:
    no = no_from_the_tool(what)
    check = [agent("Is that where the car is?"), caller("Yes.")]
    assert turned_down(parse_record(elevenlabs_call(no, *check, *GOODBYE)))
    # The caller gave another place or another car, and the call went on.
    for went_on in (tool("find_place", found()), tool("get_quote", PRICE), tool("find_place", "")):
        assert not turned_down(parse_record(elevenlabs_call(no, went_on, *GOODBYE)))
    another = [caller("My Honda needs a jump too."), agent("Okay. Where's the car right now?")]
    assert not turned_down(parse_record(elevenlabs_call(no, *another)))


@pytest.mark.parametrize(
    "no",
    [
        "We don't tow RVs right now.",
        "No, we don\u2019t tow those right now. Anything else I can help you with?",
        "I'm sorry, we only work on cars. Is there something else you need?",
        "We don't currently handle semis.",
        "Sorry, we only cover Los Angeles County.",
        "Sorry, we can't help with RVs. Anything else?",
        "Unfortunately we're not able to tow trailers.",
        "Ahora no remolcamos casas rodantes. ¿Algo más?",
        "A motorhome? Sorry, we don't tow those right now.",
        "No, we don't tow RVs right now. What do you need towed?",
        "We actually don't tow RVs.",
        "I can't help with an RV, sorry.",
        "We aren't able to haul containers.",
        "I'm sorry, we won't be able to tow a motorhome.",
        "Lo siento, no hacemos eso. ¿Le puedo ayudar con otra cosa?",
        "Lo siento, no le podemos ayudar con una casa rodante.",
        "¿Una casa rodante? Solo remolcamos carros y camionetas.",
        "No remolcamos eso ahorita. ¿En qué más le puedo servir?",
    ],
)
def test_the_agents_own_no_turns_the_job_down(no: str) -> None:
    assert turned_down(parse_record(elevenlabs_call(agent(no), *GOODBYE)))
    more_words = [
        "Hello? Are you there?",
        "What else can I do for you?",
        "Is that correct?",
        "Do you have a different vehicle that needs a tow?",
    ]
    for more in more_words:
        assert turned_down(parse_record(elevenlabs_call(agent(no), agent(more), *GOODBYE)))


@pytest.mark.parametrize(
    "said",
    [
        [
            agent("We don't tow semis. What kind of vehicle is it?"),
            caller("A Honda."),
            agent("And where is it?"),
        ],
        [agent("We don't tow RVs."), agent("Can you help me with the closest cross street?")],
        [agent("Lo siento, no podemos darle el precio en este momento.")],
        [agent("We don't offer payment plans, but you can pay by card.")],
        [caller("Write me a poem."), agent("I can't help with that. Do you need a tow?")],
        [agent("We don't tow RVs right now."), caller("It's a Honda."), agent("Where is it?")],
        [agent("We don't tow RVs right now."), tool("find_place", found())],
        [agent("We cover all of LA County."), caller("We don't tow it ourselves.")],
        [],
    ],
)
def test_a_call_that_went_on_wasnt_turned_down(said: list[Turns]) -> None:
    assert not turned_down(parse_record(elevenlabs_call(*said, *GOODBYE)))

"""Reading a finished call back from ElevenLabs.

ElevenLabs keeps a record of every call: who said what and when, which tools the agent
used and what they answered, how long the call lasted and what it cost. This file asks
for that record and keeps only the parts the review needs, in the order they happened.

The record also holds the caller's whole phone number, so it's never logged and never
saved: only what the review works out from it is.
"""

import asyncio
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from towdemo.calls import CONVERSATION_ID, START_PROCEDURES, values_fingerprint
from towdemo.google import HttpError, JsonObject
from towdemo.jobs import NEARBY_DEGREES
from towdemo.models import FindPlaceAnswer, FoundPlace, GetQuoteAnswer

logger = logging.getLogger(__name__)

RECORD_URL = "https://api.elevenlabs.io/v1/convai/conversations/"
READ_SECONDS = 8.0
"""The longest we wait for ElevenLabs' answer."""

OVER = {"done", "failed"}
"""The statuses of a call that ended and was written up. Before that a call is
"initiated", "in-progress" or "processing"."""

REPLY_WAIT = "convai_ttf_audio_since_silence"
"""ElevenLabs' name for the seconds from the caller's last word to the agent's first sound."""

LONGEST_LINE = 4_000
"""The most letters kept of one line. Nobody says that much in one go, but a visitor can type
into their own browser call, and a giant line would make the checks slow."""
MOST_LETTERS = 40_000
"""The most letters kept of a whole call, for the same reason. A 5-minute call has about
6,000."""

CITY = re.compile(r"([^,]+), CA(?: \d{5}(?:-\d{4})?)?(?:, USA)?$")
"""The city at the end of a Google address, like "..., Santa Monica, CA 90401, USA"."""

WE_DONT = re.compile(
    r"\bwe(?: \w+)? (?:do not|don.t|cannot|can.t|only)(?: \w+)?"
    r" (?:tow|haul|work on|cover|handle|do)\b"
    r"|\b(?:cannot|can.t)(?: \w+)? help(?: you)? with\b(?! (?:that|this)\b)"
    r"|\b(?:not |aren.t |won.t be |un)able to (?:tow|haul|work on|help)\b|\bnot towing\b"
    r"|\bno (?:remolcamos|trabajamos con|cubrimos|manejamos|hacemos)\b"
    r"|\bno (?:\w+ )?podemos (?:remolcar|ayudar)|\bs[oó]lo (?:remolcamos|trabajamos|cubrimos)\b",
    re.IGNORECASE,
)
"""How the agent turns a job down in its own words: "we don't tow RVs right now". Not "I can't
help with that", which it also says when someone asks for a poem."""
NOTHING_NEW = re.compile(
    r"\b(?:anything|something|what) else\b|\bhelp you\b|\bcan i help\b"
    r"|\b(?:another|different|other) (?:vehicle|car)\b|\bis that (?:where|right|correct)\b"
    r"|^hello\b|\b(?:are you|still) (?:there|with me)\b"
    r"|\balgo m[aá]s\b|\botra cosa\b|\bqu[eé] m[aá]s\b|\bayudar|\b(?:es|sigue|est[aá]) ah[ií]\b",
    re.IGNORECASE,
)
"""Questions that fit after a no: "anything else?", "are you still there?", "is that where the
car is?". Any other question means the call went on."""


class CallRecordError(Exception):
    """ElevenLabs didn't give a readable record: it didn't answer in time, refused, or
    answered something we don't understand."""


class RecordHttp(Protocol):
    """What reading a record needs from the web client."""

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject: ...


@dataclass(frozen=True)
class Line:
    """Something one of them said."""

    by_caller: bool
    text: str
    at: float
    """Seconds into the call."""
    waited: float = 0.0
    """How long the caller waited for this reply to start, in seconds (0 when unknown)."""


@dataclass(frozen=True)
class ToolUse:
    """One of our own tools the agent used, like find_place."""

    name: str
    answer: str
    """What our server answered, as JSON text ("" if the call ended first)."""
    seconds: float


@dataclass(frozen=True)
class CallRecord:
    conversation_id: str
    agent_id: str
    status: str
    seconds: int
    dollars: Decimal | None
    """What ElevenLabs charged, in US dollars, or None if it didn't say."""
    agent_hung_up: bool
    """True when the agent ended the call itself, after a goodbye."""
    events: list[Line | ToolUse]
    """What was said and which tools ran, in order."""
    start_values: dict[str, Any] = field(default_factory=dict)
    """The opening values the call really started with."""
    other_settings: bool = False
    """True when the call started with settings or procedures our page never asks for."""

    @property
    def is_over(self) -> bool:
        return self.status in OVER

    @property
    def never_connected(self) -> bool:
        """True for a call that was announced but never began: nobody said anything, and it
        never got further than starting."""
        return self.status in {"initiated", "failed"} and not self.events

    @property
    def caller_lines(self) -> list[Line]:
        return [event for event in self.events if isinstance(event, Line) and event.by_caller]


# The parts of ElevenLabs' answer we use. Everything else in it is ignored.


class _ToolCall(BaseModel):
    request_id: str = ""
    tool_name: str = ""
    type: str | None = None


class _ToolResult(BaseModel):
    request_id: str = ""
    result_value: str | None = None
    tool_latency_secs: float | None = None


class _Metric(BaseModel):
    elapsed_time: float = 0.0


class _Metrics(BaseModel):
    metrics: dict[str, _Metric] | None = None


class _Turn(BaseModel):
    role: str
    message: str | None = None
    tool_calls: list[_ToolCall] | None = None
    tool_results: list[_ToolResult] | None = None
    time_in_call_secs: float | None = None
    conversation_turn_metrics: _Metrics | None = None


class _Metadata(BaseModel):
    call_duration_secs: float = 0
    cost_fiat: float | None = None
    termination_reason: str | None = None


class _Start(BaseModel):
    dynamic_variables: dict[str, Any] | None = None
    conversation_config_override: dict[str, Any] | None = None
    start_procedure_ids: list[str] | None = None
    procedure_ids: list[str] | None = None
    starting_workflow_node_id: str | None = None
    custom_llm_extra_body: dict[str, Any] | None = None
    tool_mock_config: dict[str, Any] | None = None

    def has_other_settings(self) -> bool:
        """True when the call started with something our page never sends. The page only
        sends the opening values and the two procedures."""
        never_sent = [
            self.conversation_config_override,
            self.procedure_ids,
            self.starting_workflow_node_id,
            self.custom_llm_extra_body,
        ]
        mocked = (self.tool_mock_config or {}).get("mocking_strategy") or "none"
        return (
            any(_has_a_value(setting) for setting in never_sent)
            or mocked != "none"
            or sorted(self.start_procedure_ids or []) != sorted(START_PROCEDURES)
        )


class _Answer(BaseModel):
    conversation_id: str
    agent_id: str
    status: str
    transcript: list[_Turn] | None = None
    metadata: _Metadata
    conversation_initiation_client_data: _Start | None = None


async def read_call(http: RecordHttp, api_key: str, conversation_id: str) -> CallRecord | None:
    """The record of one call, or None when ElevenLabs has no call with this id (a browser
    call's pass that was never used). CallRecordError when it can't be read right now."""
    if not CONVERSATION_ID.fullmatch(conversation_id):
        raise CallRecordError("Not a call id")
    try:
        async with asyncio.timeout(READ_SECONDS):
            answer = await http.get_json(
                RECORD_URL + conversation_id, {}, headers={"xi-api-key": api_key}
            )
    except HttpError as error:
        if error.status == 404:
            return None
        logger.warning("ElevenLabs' record of %s: status %s", conversation_id, error.status)
        raise CallRecordError from error
    except Exception as error:
        # A dropped connection on Cloudflare is a JavaScript error, so every kind counts here.
        # Only the kind of error is logged, never the request: it carried our key.
        logger.warning("ElevenLabs' record of %s: %s", conversation_id, type(error).__name__)
        raise CallRecordError from error
    try:
        return parse_record(answer)
    except ValidationError as error:
        # Only which fields were wrong: the values can hold the caller's phone number.
        wrong = [".".join(str(part) for part in issue["loc"]) for issue in error.errors()[:5]]
        logger.error("ElevenLabs' record of %s had an unexpected shape: %s", conversation_id, wrong)
        raise CallRecordError("Unexpected shape") from None


def parse_record(answer: JsonObject) -> CallRecord:
    """ElevenLabs' answer, cut down to what the review uses."""
    found = _Answer.model_validate(answer)
    start = found.conversation_initiation_client_data or _Start()
    values = start.dynamic_variables or {}
    dollars = found.metadata.cost_fiat
    return CallRecord(
        conversation_id=found.conversation_id,
        agent_id=found.agent_id,
        status=found.status,
        seconds=max(0, round(found.metadata.call_duration_secs)),
        # Through text, so 0.36 stays 0.36 instead of 0.35999999999999998668.
        dollars=None if dollars is None else Decimal(str(dollars)),
        agent_hung_up=(found.metadata.termination_reason or "").startswith("end_call"),
        events=_events(found.transcript or []),
        # ElevenLabs adds its own values, like the time and the call's id, as "system__...".
        start_values={k: v for k, v in values.items() if not k.startswith("system__")},
        other_settings=start.has_other_settings(),
    )


def _events(turns: list[_Turn]) -> list[Line | ToolUse]:
    """The lines and our own tools, in order. A tool sits where the agent asked for it, with
    the answer that came back later. ElevenLabs' built-in tools (hanging up, starting a
    procedure) are left out."""
    results = {result.request_id: result for turn in turns for result in turn.tool_results or []}
    events: list[Line | ToolUse] = []
    letters_left = MOST_LETTERS
    for turn in turns:
        text = (turn.message or "").strip()[: min(LONGEST_LINE, letters_left)]
        letters_left -= len(text)
        # A caller who says nothing for a while comes through as "...".
        if text.strip(". …"):
            metrics = turn.conversation_turn_metrics
            wait = (metrics.metrics or {}).get(REPLY_WAIT) if metrics else None
            events.append(
                Line(
                    by_caller=turn.role == "user",
                    text=text,
                    at=turn.time_in_call_secs or 0.0,
                    waited=wait.elapsed_time if wait else 0.0,
                )
            )
        for call in turn.tool_calls or []:
            if call.type == "system":
                continue
            result = results.get(call.request_id)
            events.append(
                ToolUse(
                    name=call.tool_name,
                    answer=(result.result_value or "") if result else "",
                    seconds=(result.tool_latency_secs or 0.0) if result else 0.0,
                )
            )
    return events


def _has_a_value(settings: Any) -> bool:
    """True if any setting, however deep, was really set (ElevenLabs lists the rest as null)."""
    if isinstance(settings, dict):
        return any(_has_a_value(value) for value in settings.values())
    return settings is not None


def was_changed(record: CallRecord, values_key: str | None) -> bool:
    """True when a browser call didn't start the way the server said: other opening values,
    or settings our page never sets. They pass through the visitor's browser, so a visitor
    can change them, and then the call says nothing about the dispatcher.

    `values_key` is the fingerprint saved when the call started. There's none for a phone
    call: the server starts those itself, so nobody can change them.
    """
    if not values_key:
        return False
    return record.other_settings or values_fingerprint(record.start_values) != values_key


def city_near(record: CallRecord, lat: Any, lng: Any) -> str:
    """The city of a map point the agent used in this call, or "". It comes from Google's own
    address in find_place's answers, never from what someone said."""
    if not (isinstance(lat, int | float) and isinstance(lng, int | float)):
        return ""
    for place in _found_places(record):
        near = abs(place.lat - lat) < NEARBY_DEGREES and abs(place.lng - lng) < NEARBY_DEGREES
        city = CITY.search(place.address) if near else None
        if city:
            return city.group(1).strip()
    return ""


def turned_down(record: CallRecord) -> bool:
    """True when the call ended with a job we don't do. The no can come from a tool (a place
    outside our area, a vehicle we don't work on) or from the agent itself ("we don't tow RVs
    right now"). It stops counting when the call goes on after it, with another lookup or a
    new question."""
    said_no = False
    for event in record.events:
        if isinstance(event, ToolUse):
            if event.name in ("find_place", "get_quote"):
                said_no = _was_a_no(event)
        elif not event.by_caller:
            sentences = re.split(r"(?<=[.!?])\s", event.text)
            if WE_DONT.search(event.text):
                said_no = True
            elif any(one.endswith("?") and not NOTHING_NEW.search(one) for one in sentences):
                said_no = False
    return said_no


def _was_a_no(tool: ToolUse) -> bool:
    try:
        if tool.name == "get_quote":
            return bool(GetQuoteAnswer.model_validate_json(tool.answer).decline)
        place = FindPlaceAnswer.model_validate_json(tool.answer)
    except ValidationError:
        return False
    return bool(place.out_of_area) or place.covered is False


def _found_places(record: CallRecord) -> Iterator[FoundPlace]:
    """Every place find_place gave the agent in this call."""
    for event in record.events:
        if not isinstance(event, ToolUse) or event.name != "find_place":
            continue
        try:
            answer = FindPlaceAnswer.model_validate_json(event.answer)
        except ValidationError:
            continue
        for place in (answer.pickup, answer.dropoff):
            if place:
                yield place
        yield from answer.places or []
        yield from answer.dropoff_places or []

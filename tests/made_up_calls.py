"""Made-up calls for the tests, in the shape ElevenLabs gives a finished call back.

`elevenlabs_call` builds the whole answer from short lines: `agent("...")`, `caller("...")`
and `tool("get_quote", {...})`. Everyone and everything in these calls is invented.
"""

import itertools
from typing import Any

from towdemo.calls import START_PROCEDURES, call_start_values
from towdemo.google import JsonObject

CALL = "conv_test000000000000000000000001"
AGENT = "agent_test"

type Turns = list[dict[str, Any]]

_request_ids = itertools.count(1)


def agent(text: str, at: float = 0, waited: float | None = None) -> Turns:
    """Something the agent said `at` seconds into the call, after the caller `waited`."""
    metrics = None
    if waited is not None:
        metrics = {"metrics": {"convai_ttf_audio_since_silence": {"elapsed_time": waited}}}
    return [_turn("agent", text, at) | {"conversation_turn_metrics": metrics}]


def caller(text: str, at: float = 0) -> Turns:
    return [_turn("user", text, at)]


def tool(name: str, answer: str = "{}", seconds: float = 4.0, kind: str = "webhook") -> Turns:
    """One tool the agent used, and what came back: ElevenLabs keeps them as two entries."""
    request = f"request-{next(_request_ids)}"
    used = {"request_id": request, "tool_name": name, "type": kind}
    result = used | {"result_value": answer, "tool_latency_secs": seconds, "is_error": False}
    return [
        _turn("agent", None, 0) | {"tool_calls": [used]},
        _turn("agent", None, 0) | {"tool_results": [result]},
    ]


def _turn(role: str, text: str | None, at: float) -> dict[str, Any]:
    return {
        "role": role,
        "message": text,
        "time_in_call_secs": at,
        "tool_calls": [],
        "tool_results": [],
        "conversation_turn_metrics": None,
    }


def found(pickup: str = "1 Made Up St, Santa Monica, CA 90401, USA", lat: float = 34.01) -> str:
    """What find_place answered: one place, at `lat`, -118.49."""
    place = f'{{"name": "Made Up", "address": "{pickup}", "lat": {lat}, "lng": -118.49}}'
    return f'{{"ok": true, "found": 1, "message_for_agent": "Read it back.", "pickup": {place}}}'


PRICE = '{"ok": true, "message_for_agent": "Say: \\"It\'s going to be $160.\\"", "price": 160}'

BOOKED_CALL: list[Turns] = [
    tool("start_procedure", kind="system"),
    agent("BSV Towing, this is Daniel, how can I help you?"),
    caller("My car won't start. I'm at 1 Made Up Street.", 4),
    agent("One sec, I'll pull that up.", 10, waited=1.2),
    tool("find_place", found()),
    agent("I have the pickup at 1 Made Up Street in Santa Monica. Is that correct?", 15),
    caller("Yes.", 20),
    agent("One moment for the quote, please.", 21),
    tool("get_quote", PRICE, 5.9),
    agent("So it's going to be one hundred sixty dollars. Would you like me to send it?", 27),
    caller("Yes, please.", 33),
    agent("One moment while I get this saved.", 35),
    tool("save_call_details", '{"ok": true, "saved": true}'),
    agent("You're all set. Anything else?", 40),
    caller("No, thank you so much.", 44),
    agent("Thanks for calling BSV Towing. See you in a bit.", 46),
    tool("end_call", kind="system"),
]
"""A good call: every promise kept, and every fact came from a tool."""


def elevenlabs_call(*parts: Turns, **changes: Any) -> JsonObject:
    """ElevenLabs' answer about one call. `changes` can set: conversation_id, agent_id,
    status, seconds, dollars, ended, values, overrides, procedures, and in `start` anything
    else about how the call began."""
    values = changes.get("values", call_start_values())
    return {
        "conversation_id": changes.get("conversation_id", CALL),
        "agent_id": changes.get("agent_id", AGENT),
        "status": changes.get("status", "done"),
        "user_id": "+13105550147",
        "transcript": list(itertools.chain.from_iterable(parts)),
        "metadata": {
            "call_duration_secs": changes.get("seconds", 50),
            "cost_fiat": changes.get("dollars", 0.363),
            "termination_reason": changes.get("ended", "end_call tool was called."),
        },
        "conversation_initiation_client_data": {
            "dynamic_variables": values | {"system__call_duration_secs": 50, "system__time": "x"},
            "conversation_config_override": changes.get(
                "overrides", {"tts": {"voice_id": None}, "conversation": {"text_only": None}}
            ),
            "start_procedure_ids": changes.get("procedures", START_PROCEDURES),
            # What ElevenLabs writes when nobody set them.
            "procedure_ids": None,
            "starting_workflow_node_id": None,
            "custom_llm_extra_body": {},
            "tool_mock_config": {"mocking_strategy": "none", "mocked_tool_names": []},
        }
        | changes.get("start", {}),
    }

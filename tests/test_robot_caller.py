"""Tests for the robot caller's own code: its callers, how it measures a call, and what happens
when one fails. They make no call: ElevenLabs' record here is made up."""

import asyncio
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

import robot_caller
from robot_callers import CALLERS, Caller
from towdemo.call_record import REPLY_WAIT
from towdemo.calls import call_start_values


def reply(at: float, text: str, wait: float, model: str = "main-model") -> dict[str, Any]:
    return {
        "time_in_call_secs": at,
        "message": text,
        "conversation_turn_metrics": {
            "metrics": {"convai_ttf_audio_since_silence": {"elapsed_time": wait}}
        },
        "llm_usage": {"model_usage": {model: {}}},
        "tool_results": [],
    }


def tool(at: float, name: str, answer: str, seconds: float = 5.0) -> dict[str, Any]:
    result = {
        "type": "webhook",
        "tool_name": name,
        "result_value": answer,
        "tool_latency_secs": seconds,
    }
    return {"time_in_call_secs": at, "message": None, "tool_results": [result]}


def record(*turns: dict[str, Any]) -> dict[str, Any]:
    return {"metadata": {"call_duration_secs": 100}, "transcript": list(turns)}


PRICE = '{"ok":true,"message_for_agent":"Say: So it\'s going to be $160."}'
BOOKED = '{"ok":true,"message_for_agent":"It\'s booked. Now say..."}'


def test_it_finds_when_the_price_and_the_booking_came() -> None:
    found = robot_caller.measure(
        record(
            tool(20, "find_place", '{"ok":true}'),
            tool(50, "get_quote", '{"ok":false,"message_for_agent":"Still missing: the color"}'),
            tool(60, "get_quote", PRICE),
            tool(70, "get_quote", PRICE),
            tool(80, "save_call_details", '{"ok":false,"message_for_agent":"Not booked yet"}'),
            tool(90, "save_call_details", BOOKED, 4.24),
        )
    )
    assert (found["seconds_to_price"], found["seconds_to_book"]) == (60, 90)
    assert found["tool_seconds"]["save_call_details"] == [5.0, 4.2]


def test_the_wait_leaves_out_the_greeting() -> None:
    found = robot_caller.measure(
        record(
            reply(0, "BSV Towing, how can I help you?", 9.0),
            reply(5, "Where's the car?", 0.6),
            reply(9, "What color is it?", 1.0),
            reply(15, "Okay, one sec.", 2.5),
        )
    )
    assert (found["typical_wait"], found["longest_wait"]) == (1.0, 2.5)


def test_it_counts_the_replies_the_backup_model_gave() -> None:
    found = robot_caller.measure(
        record(reply(1, "Hi.", 0.5), reply(2, "Okay.", 0.5), reply(3, "Yes.", 0.5, "backup"))
    )
    assert found["replies_by_model"] == {"main-model": 2, "backup": 1}


def test_a_call_with_no_price_has_no_times() -> None:
    found = robot_caller.measure(record())
    assert found["seconds_to_price"] is None and found["seconds_to_book"] is None
    assert found["typical_wait"] is None


def test_a_call_that_was_cut_off_is_still_measured() -> None:
    cut_off = {"time_in_call_secs": 9, "message": None, "tool_results": None}
    no_time = tool(10, "find_place", "")
    no_time["tool_results"][0]["tool_latency_secs"] = None
    assert robot_caller.measure(record(cut_off, no_time))["tool_seconds"] == {"find_place": [0]}
    assert robot_caller.measure({"metadata": None, "transcript": None})["seconds"] is None
    empty = {"conversation_turn_metrics": {"metrics": {REPLY_WAIT: {}}}, "tool_results": [{}]}
    assert robot_caller.measure({"transcript": [empty]})["typical_wait"] is None


def test_a_failed_call_never_costs_the_other_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(robot_caller, "RESULTS", tmp_path / "results.json")
    first, second, third = CALLERS[:3]
    robot_caller.save([first, second], [{"caller": first.name, "score": 1}, OSError("no line")])
    robot_caller.save([third], [{"caller": third.name, "score": 3}])
    saved = json.loads((tmp_path / "results.json").read_text())
    assert [(one["caller"], one["score"]) for one in saved] == [(first.name, 1), (third.name, 3)]


def fake_calls(monkeypatch: pytest.MonkeyPatch, results: Path) -> list[str]:
    """Swaps the paid parts for fakes. The second caller's call fails. Gives what happened."""
    happened: list[str] = []

    async def one_call(caller: Caller, *_: object) -> dict[str, Any]:
        happened.append(caller.name)
        if caller == CALLERS[1]:
            raise OSError("The line dropped")
        return {"caller": caller.name}

    monkeypatch.setattr(robot_caller, "RESULTS", results)
    monkeypatch.setattr(robot_caller, "one_call", one_call)
    monkeypatch.setattr(robot_caller, "database", happened.append)
    monkeypatch.setattr(robot_caller, "missing_voices", lambda callers: [])
    return happened


def test_all_ten_are_called_and_one_failure_loses_only_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    happened = fake_calls(monkeypatch, tmp_path / "results.json")
    asyncio.run(robot_caller.main([]))
    assert happened == ["SELECT 1", *(caller.name for caller in CALLERS)]
    saved = json.loads((tmp_path / "results.json").read_text())
    assert [one["caller"] for one in saved] == [c.name for c in CALLERS if c != CALLERS[1]]


def test_nobody_is_called_when_the_database_or_a_voice_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    happened = fake_calls(monkeypatch, tmp_path / "results.json")
    monkeypatch.setattr(robot_caller, "missing_voices", lambda callers: ["Paulina"])
    with pytest.raises(SystemExit, match="Paulina"):
        asyncio.run(robot_caller.main([]))
    monkeypatch.setattr(robot_caller, "missing_voices", lambda callers: [])

    def refuse(command: str) -> None:
        raise RuntimeError("The database refused")

    monkeypatch.setattr(robot_caller, "database", refuse)
    with pytest.raises(RuntimeError):
        asyncio.run(robot_caller.main([]))
    assert not happened


def test_a_missing_voice_is_noticed_however_the_mac_writes_the_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def voices(*lines: str) -> None:
        listed = subprocess.CompletedProcess([], 0, stdout="\n".join(lines))
        monkeypatch.setattr(subprocess, "run", lambda *_, **__: listed)

    needed = [caller for caller in CALLERS if caller.voice in ("Samantha", "Paulina")]
    voices("Samantha            en_US    # Hello!", "Paulina             es_MX    # ¡Hola!")
    assert robot_caller.missing_voices(needed) == []
    voices("Samantha (English (US)) en_US # Hello!", "Paulina (Spanish (Mexico)) es_MX # ¡Hola!")
    assert robot_caller.missing_voices(needed) == []
    voices("Samantha            en_US    # Hello!")
    assert set(robot_caller.missing_voices(needed)) == {"Paulina"}


def test_the_saved_reasons_leave_out_what_was_said() -> None:
    saved = json.loads(Path(robot_caller.__file__).with_name("robot_results.json").read_text())
    assert all(set(reason) == {"points", "text"} for one in saved for reason in one["reasons"])


def test_only_a_real_call_id_goes_into_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(robot_caller, "database", sent.append)
    with pytest.raises(RuntimeError):
        robot_caller.write_down("conv_1'); DROP TABLE jobs; --", call_start_values())
    assert not sent
    robot_caller.write_down("conv_1234abcd", call_start_values())
    assert "'conv_1234abcd'" in sent[0]


def test_the_ten_callers_are_made_up_and_different() -> None:
    assert len({caller.name for caller in CALLERS}) == len(CALLERS) == 10
    for caller in CALLERS:
        for number in re.findall(r"\d{3}-\d{3}-\d{4}", caller.story):
            assert "-555-01" in number, "only numbers nobody has"

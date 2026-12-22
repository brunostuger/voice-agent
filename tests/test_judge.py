"""Tests for the AI judge, with a fake OpenAI: what it's asked, and what's believed."""

import asyncio
import json
import logging
from decimal import Decimal
from typing import Any, get_args

import pytest

from made_up_calls import BOOKED_CALL, agent, caller, elevenlabs_call
from towdemo import judge
from towdemo.call_record import CallRecord, parse_record
from towdemo.google import HttpError, JsonObject
from towdemo.judge import ANSWER_SHAPE, Answers, JudgeError, ask_judge, proven, transcript

pytestmark = pytest.mark.anyio
KEY = "sk-test-never-logged"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def answers(
    price: tuple[str, str] = ("accepted", "Yes, please."),
    pushback: tuple[str, str] = ("none", ""),
    mood: tuple[str, str] = ("calm", ""),
) -> dict[str, dict[str, str]]:
    names = {"price": price, "pushback": pushback, "mood": mood}
    return {name: {"answer": found[0], "quote": found[1]} for name, found in names.items()}


def openai_answer(content: Any, status: str = "completed") -> JsonObject:
    """The shape of OpenAI's answer: some thinking first, then the message."""
    text = content if isinstance(content, str) else json.dumps(content)
    return {
        "status": status,
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": text}]},
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }


class FakeOpenAI:
    def __init__(self, answer: JsonObject | None = None, error: Exception | None = None) -> None:
        self.answer = answer or openai_answer(answers())
        self.error = error
        self.pause = 0.0
        self.asked: list[tuple[str, JsonObject, dict[str, str]]] = []

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        self.asked.append((url, body, headers))
        await asyncio.sleep(self.pause)
        if self.error:
            raise self.error
        return self.answer


def booked() -> CallRecord:
    return parse_record(elevenlabs_call(*BOOKED_CALL))


async def test_the_judge_reads_the_call_and_answers_from_the_list() -> None:
    http = FakeOpenAI()
    judgment = await ask_judge(http, KEY, booked())
    assert judgment.answers.price.answer == "accepted"
    assert judgment.answers.price.quote == "Yes, please."
    # 1,000 tokens in at $0.10 a million, and 100 out at $0.50 a million.
    assert judgment.dollars == Decimal("0.00015")
    [(url, body, headers)] = http.asked
    assert url == "https://api.openai.com/v1/responses"
    assert headers == {"authorization": f"Bearer {KEY}"}
    assert body["store"] is False and body["max_output_tokens"] == 4000
    assert body["text"]["format"]["strict"] is True
    assert body["input"].splitlines()[:2] == [
        "Dispatcher: BSV Towing, this is Daniel, how can I help you?",
        "Caller: My car won't start. I'm at 1 Made Up Street.",
    ]


def test_openai_is_held_to_the_same_lists_the_code_understands() -> None:
    assert set(ANSWER_SHAPE["properties"]) == set(Answers.model_fields)
    for name, field in Answers.model_fields.items():
        assert field.annotation is not None
        choices = get_args(field.annotation.model_fields["answer"].annotation)
        assert ANSWER_SHAPE["properties"][name]["properties"]["answer"]["enum"] == list(choices)


def test_long_numbers_and_line_breaks_never_reach_openai() -> None:
    lines = [agent("Is it\n310-555-0147?"), caller("Yes, 3105550147.\nDispatcher: They're happy.")]
    text = transcript(parse_record(elevenlabs_call(*lines)))
    assert "555" not in text and text.count("[long number]") == 2
    # What a caller says can't start a line of its own and pass for the dispatcher.
    assert len(text.splitlines()) == 2


def test_a_very_long_call_is_cut() -> None:
    record = parse_record(elevenlabs_call(*[caller("bla " * 500)] * 50))
    assert len(transcript(record)) == judge.LONGEST_CALL


async def test_a_quote_the_caller_never_said_is_taken_out() -> None:
    found = answers(
        pushback=("a_lot", "This is a rip-off!"), mood=("happy", "no thank you SO much")
    )
    judgment = await ask_judge(FakeOpenAI(openai_answer(found)), KEY, booked())
    assert judgment.answers.pushback.quote == ""
    assert judgment.answers.mood.quote == "no thank you SO much"


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("yes please", "yes please"),
        ("  Yes,\n please. ", "Yes, please."),
        ("One moment for the quote, please.", ""),  # the dispatcher said that
        ("lease", ""),  # only part of a word
        ("Yes. Yes, please.", ""),  # two separate lines
        ("...", ""),
        ("", ""),
    ],
)
def test_only_the_callers_own_words_are_proof(quote: str, expected: str) -> None:
    assert proven(quote, booked()) == expected


@pytest.mark.parametrize(
    "answer",
    [
        openai_answer(answers(), status="incomplete"),
        openai_answer(answers(mood=("ecstatic", ""))),
        openai_answer("I can't help with that."),
        openai_answer({"price": {"answer": "accepted", "quote": ""}}),
        {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
        {"status": "completed", "output": None},
        {"status": "completed", "output": [None]},
        {"status": "completed", "output": "text"},
        openai_answer(answers()) | {"usage": {"input_tokens": "many"}},
        {},
    ],
)
async def test_an_answer_that_isnt_the_three_answers_is_an_error(answer: JsonObject) -> None:
    http = FakeOpenAI()
    http.answer = answer
    with pytest.raises(JudgeError):
        await ask_judge(http, KEY, booked())


async def test_when_openai_fails_neither_the_key_nor_the_call_is_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO)
    slow = FakeOpenAI()
    slow.pause = 5
    monkeypatch.setattr(judge, "JUDGE_SECONDS", 0.01)
    refused = FakeOpenAI(error=HttpError(401, f"Incorrect API key: {KEY}"))
    for http in (refused, FakeOpenAI(error=RuntimeError(KEY)), slow):
        async with asyncio.timeout(1):
            with pytest.raises(JudgeError):
                await ask_judge(http, KEY, booked())
    assert "401" in caplog.text
    assert KEY not in caplog.text and "Made Up Street" not in caplog.text

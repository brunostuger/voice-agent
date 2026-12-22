"""The judge's exam, replayed: the saved answers from judge_exam.py must still give every
made-up call its right score. No key and no internet needed.

If the judge's instructions, its model or a call changes, the saved answers don't fit
anymore, and the test asks for a new run with the real judge.
"""

import json
from typing import Any, get_args

import pytest

from judge_exam import QUESTIONS, SAVED, TIMES, Result, report, take
from known_calls import FINAL_CALLS, KNOWN_CALLS, PRACTICE_CALLS, KnownCall
from test_judge import openai_answer
from towdemo.google import JsonObject
from towdemo.judge import Answers
from towdemo.scoring import HOW_IT_ENDED, MISTAKES

pytestmark = pytest.mark.anyio
ANSWERS: dict[str, dict[str, Any]] = json.loads(SAVED.read_text())
RUN_IT_AGAIN = "Run the real exam again: uv run --env-file .env tests/judge_exam.py"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def replay(call: KnownCall, answers: dict[str, dict[str, str]]) -> Result:
    """The call's score when the judge gives these answers."""

    async def judge(question: JsonObject) -> JsonObject:
        return openai_answer(answers)

    return await take(call, judge)


@pytest.mark.parametrize("call", KNOWN_CALLS, ids=lambda call: call.name)
async def test_every_call_gets_its_right_score(call: KnownCall) -> None:
    assert call.name in ANSWERS, RUN_IT_AGAIN
    saved = ANSWERS[call.name]
    runs = [await replay(call, answers) for answers in saved["answers"]]
    assert {run.question for run in runs} == {saved["question"]}, RUN_IT_AGAIN
    # An AI can slip once in its 3 reads. Twice on the same call is a mistake to fix.
    assert len(runs) == TIMES and sum(not run.is_right for run in runs) <= 1, report([runs])


async def test_the_exam_notices_a_wrong_answer() -> None:
    call = next(call for call in PRACTICE_CALLS if call.mood == "upset")
    answers = json.loads(json.dumps(ANSWERS[call.name]["answers"][0]))
    assert (await replay(call, answers)).is_right
    answers["mood"]["answer"] = "calm"
    wrong = await replay(call, answers)
    assert not wrong.is_right and wrong.wrong_answers == ["mood: calm, not upset"]
    assert "MISS" in report([[wrong]]) and "0 of 1 right" in report([[wrong]])


async def test_the_right_score_for_the_wrong_reason_is_a_miss() -> None:
    # Two points off either way: this caller said no to the price, and wasn't upset.
    call = next(call for call in PRACTICE_CALLS if call.lost == ["Said no to the price"])
    answers = json.loads(json.dumps(ANSWERS[call.name]["answers"][0]))
    answers["price"]["answer"] = "thinking"
    answers["mood"] = {"answer": "upset", "quote": answers["price"]["quote"]}
    wrong = await replay(call, answers)
    assert wrong.score == call.score and not wrong.is_right


def test_the_exam_covers_every_ending_every_mistake_and_every_answer() -> None:
    assert (len(PRACTICE_CALLS), len(FINAL_CALLS)) == (20, 10)
    assert {call.name for call in KNOWN_CALLS} == set(ANSWERS) and len(ANSWERS) == 30
    assert {call.ended for call in KNOWN_CALLS} == set(HOW_IT_ENDED)
    lost = {reason for call in KNOWN_CALLS for reason in call.lost}
    assert {words for _, words in MISTAKES.values()} <= lost
    for question in QUESTIONS:
        shape = Answers.model_fields[question].annotation
        assert shape is not None
        choices = get_args(shape.model_fields["answer"].annotation)
        assert {getattr(call, question) for call in KNOWN_CALLS} == set(choices)

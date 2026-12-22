"""The exam: does the scorer give each made-up call in known_calls.py its right score?

Every call goes through the app's real review (after_call.py), on a small database filled
the way the agent's tools would have filled it. Only ElevenLabs and Slack are fake. A call
passes only when the score is right for the right reasons.

This command asks the real AI judge about every call, 3 times each, prints the results and
saves the judge's answers in judge_answers.json. It needs the OpenAI key in .env, and it
costs about a cent:

    uv run --env-file .env tests/judge_exam.py

With --without-rules it takes the rules out of the judge's instructions first, to see whether
the exam is hard enough to notice. That run only prints, and saves nothing.

The tests (test_judge_exam.py) replay the saved answers, so they need no key and no internet.
"""

import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from known_calls import FINAL_CALLS, KNOWN_CALLS, PRACTICE_CALLS, KnownCall
from made_up_calls import AGENT, CALL, elevenlabs_call
from sqlite_d1 import SqliteD1
from towdemo import judge, visitors
from towdemo.after_call import ReviewSetup, review_call
from towdemo.call_record import ToolUse, parse_record
from towdemo.calls import call_start_values, values_fingerprint
from towdemo.checks import LETTERS_A_SECOND
from towdemo.database import D1Database
from towdemo.google import HttpError, JsonObject
from towdemo.judge import answer_text
from towdemo.models import SCORE_REASONS

SAVED = Path(__file__).with_name("judge_answers.json")
TIMES = 3
"""How often the real judge reads each call: an AI can answer differently the next time."""
AT_ONCE = 10
"""How many calls the real judge reads at the same time."""
QUESTIONS = ("price", "pushback", "mood")
SETUP = ReviewSetup("elevenlabs-key", AGENT, "openai-key", "https://hooks.slack.com/services/T/B/x")
"""Pretend keys. The command adds the real OpenAI key itself, and nothing goes to Slack."""

NO_RULES = """\
You get the transcript of a phone call between a towing company's dispatcher and a caller. Answer \
three questions about the caller: price (what they did with the price), pushback (how much they \
pushed back on the price) and mood (how they felt). For each answer, quote one sentence from the \
caller, copied letter by letter, or "" when no words show it."""

type Judge = Callable[[JsonObject], Awaitable[JsonObject]]
"""Gets the question as the app sends it to OpenAI, and gives OpenAI's answer back."""


@dataclass(frozen=True)
class Result:
    """What the scorer made of one call."""

    call: KnownCall
    ended: str
    score: int
    lost: list[str]
    """The reasons that took points off."""
    question: str
    """A fingerprint of what the judge was asked: it changes with the call, the
    instructions, the model or any other setting."""
    answers: dict[str, dict[str, str]]
    """The judge's three answers with their quotes, as it gave them."""

    @property
    def is_right(self) -> bool:
        right = (self.call.ended, self.call.score, sorted(self.call.lost))
        return (self.ended, self.score, sorted(self.lost)) == right

    @property
    def wrong_answers(self) -> list[str]:
        """The judge's answers that aren't the right ones, like "mood: upset, not calm"."""
        return [
            f"{name}: {self.answers[name]['answer']}, not {getattr(self.call, name)}"
            for name in QUESTIONS
            if self.answers[name]["answer"] != getattr(self.call, name)
        ]


class ExamWeb:
    """The internet as the review sees it: ElevenLabs with one made-up call, and the judge."""

    def __init__(self, record: JsonObject, judge: Judge) -> None:
        self.record = record
        self.judge = judge
        self.asked: JsonObject = {}
        self.answer: JsonObject = {}

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject:
        return self.record

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        self.asked = body
        self.answer = await self.judge(body)
        return self.answer

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str:
        return "ok"


async def take(call: KnownCall, judge: Judge) -> Result:
    """Puts one call through the app's own review and reads back what it saved."""
    sqlite = SqliteD1()
    database = D1Database(sqlite)
    values = call_start_values()
    record = _with_clock(call, values)
    assert await visitors.start_call(
        database,
        "visitor",
        "address",
        "browser",
        conversation_id=CALL,
        values_key=values_fingerprint(values),
    )
    await _fill(database, call, record)
    web = ExamWeb(record, judge)
    await review_call(database, web, SETUP, CALL)
    row = sqlite.connection.execute("SELECT * FROM call_reviews").fetchone()
    if row is None or row["score"] is None:
        raise RuntimeError(f"No score for this call: {call.name}")
    reasons = SCORE_REASONS.validate_json(row["reasons"])
    return Result(
        call=call,
        ended=row["outcome"],
        score=row["score"],
        lost=[reason.text for reason in reasons if reason.points < 0],
        question=fingerprint(web.asked),
        answers=json.loads(answer_text(web.answer)),
    )


async def take_with_a_second_try(call: KnownCall, judge: Judge) -> Result:
    """OpenAI is sometimes busy or slow. Then there's no score, and the call gets one more
    try. A wrong score is never tried again: that's what the exam is for."""
    try:
        return await take(call, judge)
    except RuntimeError:
        return await take(call, judge)


def fingerprint(question: JsonObject) -> str:
    return hashlib.sha256(json.dumps(question, sort_keys=True).encode()).hexdigest()[:16]


def _with_clock(call: KnownCall, values: dict[str, str]) -> JsonObject:
    """The call as ElevenLabs gives it back, with a time for every line: each one takes as
    long as it takes to say, and each tool as long as it ran."""
    clock = 0.0
    turns: list[dict[str, Any]] = []
    for turn in call.said:
        turns.append(turn | {"time_in_call_secs": round(clock, 1)})
        clock += len(turn["message"] or "") / LETTERS_A_SECOND
        clock += sum(result["tool_latency_secs"] for result in turn["tool_results"])
    return elevenlabs_call(
        turns,
        values=values,
        seconds=round(clock) + call.seconds_after,
        ended="Client disconnected: 1000" if call.line_drops else "end_call tool was called.",
    )


async def _fill(database: D1Database, call: KnownCall, record: JsonObject) -> None:
    """Saves the price, the discount and the job, as the agent's tools did during the call."""
    cents = 0
    for event in parse_record(record).events:
        if not isinstance(event, ToolUse):
            continue
        answer = json.loads(event.answer)
        if event.name == "get_quote" and "price" in answer:
            cents = answer["price"] * 100
            trip = {"reason": "Tow", "pickup_address": "", "pickup_lat": None, "pickup_lng": None}
            await database.save_quote(CALL, 1, json.dumps(trip), cents, 0)
        elif event.name == "apply_discount":
            assert await database.give_discount(CALL, 1, cents, cents // 10)
        elif event.name == "save_call_details":
            details = json.dumps(call.details)
            assert await database.save_job(
                CALL, 1, 0, answer["status"], details, "from_quote" if cents else "none"
            )


# ---------------------------------------------------------------- the real judge


async def ask_openai_about(calls: list[KnownCall]) -> list[list[Result]]:
    """The real judge reads every call, TIMES times each. One list of results per call."""
    key = os.environ.get("OPENAI_API_KEY", "")
    if not key:
        sys.exit("No OpenAI key. Run: uv run --env-file .env tests/judge_exam.py")
    turns = asyncio.Semaphore(AT_ONCE)

    async with httpx2.AsyncClient(timeout=20) as client:

        async def openai(question: JsonObject) -> JsonObject:
            answer = await client.post(
                "https://api.openai.com/v1/responses",
                json=question,
                headers={"authorization": f"Bearer {key}"},
            )
            if answer.status_code != 200:
                raise HttpError(answer.status_code, "OpenAI refused")
            found: JsonObject = answer.json()
            return found

        async def one(call: KnownCall) -> Result:
            async with turns:
                return await take_with_a_second_try(call, openai)

        results = await asyncio.gather(*(one(call) for call in calls for _ in range(TIMES)))
    return [results[start : start + TIMES] for start in range(0, len(results), TIMES)]


def report(results: list[list[Result]]) -> str:
    """How often the scorer was right, and every miss in plain words."""
    lines = []
    for runs in results:
        call = runs[0].call
        misses = [run for run in runs if not run.is_right]
        lines.append(f"{'MISS' if misses else 'ok  '}  {call.score:>2}/10  {call.name}")
        for run in misses:
            lines.append(f"        gave {run.score}/10, {run.ended}, points off for: {run.lost}")
        for wrong in sorted({wrong for run in runs for wrong in run.wrong_answers}):
            lines.append(f"        the judge said {wrong}")
    groups = {"Practice calls": PRACTICE_CALLS, "Final calls": FINAL_CALLS, "All": KNOWN_CALLS}
    for name, calls in groups.items():
        taken = [runs for runs in results if runs[0].call in calls]
        asked = [run for runs in taken for run in runs]
        always = sum(all(run.is_right for run in runs) for runs in taken)
        right = sum(run.is_right for run in asked)
        answers = len(QUESTIONS) * len(asked)
        good = answers - sum(len(run.wrong_answers) for run in asked)
        lines.append(
            f"{name}: {always} of {len(taken)} right every time ({right} of {len(asked)} scores,"
            f" {good} of {answers} judge's answers)"
        )
    return "\n".join(lines)


def save(results: list[list[Result]]) -> None:
    answers = {
        runs[0].call.name: {
            "question": runs[0].question,
            "answers": [run.answers for run in runs],
        }
        for runs in results
    }
    SAVED.write_text(json.dumps(answers, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    without_rules = "--without-rules" in sys.argv
    if without_rules:
        judge.INSTRUCTIONS = NO_RULES
    everything = asyncio.run(ask_openai_about(KNOWN_CALLS))
    if not without_rules:
        save(everything)
    print(report(everything))

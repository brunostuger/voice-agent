"""Tests for everything after a call: its length, its score, Slack, and giving calls back.
The database is SQLite in memory running the app's real SQL (sqlite_d1.py); ElevenLabs,
OpenAI and Slack are one fake."""

import asyncio
import json
import logging
from decimal import Decimal
from typing import Any

import pytest

from made_up_calls import (
    AGENT,
    BOOKED_CALL,
    CALL,
    Turns,
    agent,
    caller,
    elevenlabs_call,
    found,
    tool,
)
from sqlite_d1 import SqliteD1
from test_judge import FakeOpenAI, answers, openai_answer
from test_slack import FakeSlack
from towdemo import budget, visitors
from towdemo.after_call import (
    GIVE_BACK_MINUTES,
    MOST_TRIES,
    SWEEP_CALLS,
    ReviewSetup,
    minutes_to_count,
    review_call,
    sweep,
)
from towdemo.calls import call_start_values, values_fingerprint
from towdemo.database import D1Database
from towdemo.google import HttpError, JsonObject
from towdemo.models import SCORE_REASONS

pytestmark = pytest.mark.anyio

SETUP = ReviewSetup("elevenlabs-key", AGENT, "openai-key", "https://hooks.slack.com/services/T/B/x")
TRIP = {
    "reason": "Tow",
    "pickup_address": "1 Made Up Street in Santa Monica",
    "pickup_lat": 34.01,
    "pickup_lng": -118.49,
    "dropoff_address": "2 Made Up Street in Santa Monica",
    "dropoff_lat": 34.01,
    "dropoff_lng": -118.49,
    "vehicle_make": "Honda",
    "vehicle_model": "Civic",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeWeb(FakeOpenAI, FakeSlack):
    """ElevenLabs, OpenAI and Slack in one, the way the Worker's web client is."""

    def __init__(self) -> None:
        FakeOpenAI.__init__(self)
        self.posted = []
        self.calls: dict[str, JsonObject] = {}
        self.down: Exception | None = None

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject:
        await asyncio.sleep(0)
        if self.down:
            raise self.down
        call = url.rsplit("/", 1)[1]
        if call not in self.calls:
            raise HttpError(404, "no such conversation")
        return self.calls[call]

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str:
        self.posted.append((url, body))
        return "ok"


class Desk:
    """One test's database and fake internet, with shortcuts."""

    def __init__(self) -> None:
        self.sqlite = SqliteD1()
        self.database = D1Database(self.sqlite)
        self.web = FakeWeb()

    async def start(self, call: str = CALL, way: str = "browser", minutes_ago: float = 10) -> None:
        """A call our server started a while ago."""
        key = values_fingerprint(call_start_values()) if way == "browser" else ""
        assert await visitors.start_call(
            self.database,
            f"visitor-{call}",
            f"address-{call}",
            "phone" if way == "phone" else "browser",
            conversation_id=call,
            values_key=key,
        )
        self.sql(
            "UPDATE demo_calls SET started_at = datetime('now', ?) WHERE conversation_id = ?",
            f"-{minutes_ago * 60:.0f} seconds",
            call,
        )

    def over(self, *parts: Turns, call: str = CALL, **changes: Any) -> None:
        """ElevenLabs has this record of the call."""
        self.web.calls[call] = elevenlabs_call(*parts, conversation_id=call, **changes)

    def job(self, status: str = "booked", price: int | None = 160_00, **details: Any) -> None:
        self.sql(
            "INSERT INTO jobs (conversation_id, job, status, details, price_cents, priced_trip)"
            " VALUES (?, (SELECT count(*) + 1 FROM jobs), ?, ?, ?, ?)",
            CALL,
            status,
            json.dumps(details),
            price,
            json.dumps(TRIP) if price else None,
        )

    def sql(self, statement: str, *values: Any) -> list[dict[str, Any]]:
        rows = self.sqlite.connection.execute(statement, values).fetchall()
        self.sqlite.connection.commit()
        return [dict(row) for row in rows]

    async def review(self, call: str = CALL, setup: ReviewSetup = SETUP) -> None:
        await review_call(self.database, self.web, setup, call)

    async def sweep(self) -> None:
        await sweep(self.database, self.web, SETUP)

    def saved(self) -> dict[str, Any]:
        [row] = self.sql("SELECT * FROM call_reviews")
        return row

    def later(self, minutes: int = 4) -> None:
        """Time passes since the last review started."""
        self.sql("UPDATE call_reviews SET claimed_at = datetime('now', ?)", f"-{minutes} minutes")

    @property
    def messages(self) -> list[str]:
        return [body["text"] for _, body in self.web.posted]


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-21")
    # The same minute all through a test, so a call's opening values stay the same.
    values = call_start_values()
    monkeypatch.setitem(globals(), "call_start_values", lambda: values)
    monkeypatch.setattr("made_up_calls.call_start_values", lambda: values)
    return Desk()


async def test_a_booked_call_is_counted_scored_saved_and_posted(desk: Desk) -> None:
    await desk.start(way="phone")
    desk.job()
    desk.over(*BOOKED_CALL, seconds=106)
    await desk.review()
    review = desk.saved()
    assert (review["outcome"], review["score"], review["seconds"]) == ("booked", 10, 106)
    assert SCORE_REASONS.validate_json(review["reasons"])[0].text == "Booked the job"
    # $0.363 at ElevenLabs, $0.032 for 2 started minutes on the phone line, and the judge.
    assert review["cost_cents"] == 40
    assert review["finished_at"] is not None
    assert desk.sql("SELECT minutes FROM demo_calls") == [{"minutes": 2}]
    [text] = desk.messages
    assert "booked, 10/10" in text
    assert "Tow · Santa Monica → Santa Monica · $160" in text
    assert "Phone call, 1 min 46 s, cost $0.40" in text


async def test_the_same_report_twice_is_scored_and_posted_once(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL)
    await asyncio.gather(desk.review(), desk.review(), desk.sweep())
    await desk.review()
    assert len(desk.web.asked) == 1
    assert len(desk.messages) == 1


async def test_a_call_that_wasnt_on_our_list_counts_too(desk: Desk) -> None:
    """Every finished call with the demo's agent costs money, however it began."""
    desk.over(*BOOKED_CALL, seconds=130)
    await asyncio.gather(desk.review(), desk.review())
    [call] = desk.sql("SELECT * FROM demo_calls")
    assert (call["conversation_id"], call["minutes"], call["visitor_id"]) == (CALL, 3, "not listed")
    counts = await desk.database.count_calls("2026-12-21", "2026-12", "", "", "", 5)
    assert (counts.today, counts.month_minutes) == (1, 3)
    assert desk.saved()["score"] is not None and len(desk.messages) == 1


async def test_unlisted_calls_use_up_nobodys_own_calls(desk: Desk) -> None:
    caller = visitors.scramble_phone("+14245550100", "a-test-secret-of-twenty-plus-characters")
    for number in range(visitors.LIMITS.per_address):
        desk.over(*BOOKED_CALL, call=f"conv_unlisted{number}")
        await desk.review(f"conv_unlisted{number}")
    left = await visitors.phone_calls_left(desk.database, caller)
    assert left.yours == visitors.LIMITS.per_visitor
    assert left.demo == visitors.LIMITS.per_day - visitors.LIMITS.per_address


async def test_a_call_given_back_that_starts_later_counts_again(desk: Desk) -> None:
    await desk.start(minutes_ago=21)
    desk.over(status="initiated", seconds=0, dollars=0)
    await desk.sweep()
    assert desk.sql("SELECT * FROM demo_calls") == []
    desk.over(*BOOKED_CALL, seconds=300, dollars=1.0)
    await desk.review()
    assert [row["minutes"] for row in desk.sql("SELECT * FROM demo_calls")] == [5]


@pytest.mark.parametrize("trouble", ["elevenlabs is down", "still being written up"])
async def test_an_unlisted_call_isnt_lost_when_it_cant_be_read_yet(
    desk: Desk, trouble: str
) -> None:
    if trouble == "still being written up":
        desk.over(*BOOKED_CALL, status="processing")
    else:
        desk.web.calls[CALL] = {"odd": "shape"}
    await desk.review()
    assert desk.sql("SELECT * FROM call_reviews") == []
    desk.sql("UPDATE demo_calls SET started_at = datetime('now', '-10 minutes')")
    desk.over(*BOOKED_CALL, seconds=130)
    await desk.sweep()
    assert desk.saved()["score"] is not None
    assert [row["minutes"] for row in desk.sql("SELECT * FROM demo_calls")] == [3]


async def test_a_call_taken_by_another_agent_isnt_reviewed(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL, agent_id="agent_of_someone_else")
    await desk.review()
    assert desk.web.asked == [] and desk.sql("SELECT * FROM call_reviews") == []


@pytest.mark.parametrize("status", ["in-progress", "processing"])
async def test_a_call_that_isnt_over_waits(desk: Desk, status: str) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL, status=status)
    await desk.review()
    assert desk.sql("SELECT * FROM call_reviews") == []
    desk.over(*BOOKED_CALL)
    await desk.sweep()
    assert desk.saved()["score"] is not None


# When something fails


async def test_when_the_judge_is_down_the_sweep_tries_again_then_goes_without(desk: Desk) -> None:
    await desk.start()
    desk.job()
    desk.over(*BOOKED_CALL)
    desk.web.error = HttpError(500, "down")
    await desk.review()
    assert desk.saved()["finished_at"] is None and desk.messages == []
    await desk.sweep()  # too soon: the first review could still be running
    assert len(desk.web.asked) == 1
    for _ in range(5):
        desk.later()
        await desk.sweep()
    assert len(desk.web.asked) == MOST_TRIES
    review = desk.saved()
    assert (review["score"], review["tries"]) == (10, MOST_TRIES)
    assert "only the facts count" in review["reasons"]
    assert len(desk.messages) == 1


async def test_when_the_judge_comes_back_it_counts(desk: Desk) -> None:
    await desk.start()
    desk.job()
    desk.over(*BOOKED_CALL)
    desk.web.error = HttpError(500, "down")
    await desk.review()
    desk.web.error = None
    desk.web.answer = openai_answer(answers(pushback=("some", "Yes, please.")))
    desk.later()
    await desk.sweep()
    assert desk.saved()["score"] == 9


async def test_when_elevenlabs_is_down_nothing_is_lost_or_given_back(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    await desk.start(minutes_ago=60)
    desk.web.down = HttpError(401, "bad key")
    await desk.review()
    desk.web.down = RuntimeError("connection dropped")
    await desk.sweep()
    assert len(desk.sql("SELECT * FROM demo_calls")) == 1
    assert desk.sql("SELECT * FROM call_reviews") == []


async def test_without_an_openai_key_calls_still_get_a_score(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL)
    await desk.review(setup=ReviewSetup("elevenlabs-key", AGENT, "", ""))
    assert desk.saved()["score"] == 4 and desk.web.asked == [] and desk.messages == []


async def test_a_broken_database_never_raises(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    await desk.start()
    desk.sql("DROP TABLE call_reviews")
    caplog.set_level(logging.INFO)
    await desk.review()
    assert "failed" in caplog.text


async def test_a_giant_typed_line_doesnt_stop_the_review(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL, caller("9" * 50_000), caller("(" * 50_000), agent("a" * 50_000))
    await desk.review()
    assert desk.saved()["score"] is not None and len(desk.messages) == 1


# Calls that get no score


async def test_a_silent_caller_costs_no_judge(desk: Desk) -> None:
    await desk.start()
    desk.over(agent("BSV Towing, how can I help you?"), caller("..."), seconds=9)
    await desk.review()
    assert (desk.saved()["outcome"], desk.saved()["score"]) == ("silent", None)
    assert desk.web.asked == []
    assert "the caller never spoke" in desk.messages[0]


async def test_a_call_the_visitor_changed_gets_no_score_but_bruno_hears_of_it(desk: Desk) -> None:
    await desk.start()
    changed = call_start_values() | {"company_name": "Evil Towing"}
    desk.over(*BOOKED_CALL, values=changed, dollars=0.2)
    await desk.review()
    assert (desk.saved()["outcome"], desk.saved()["score"]) == ("changed", None)
    assert desk.web.asked == []
    assert desk.sql("SELECT minutes FROM demo_calls") == [{"minutes": 1}]  # it still cost money
    [text] = desk.messages
    assert "the visitor changed its settings" in text and "/10" not in text
    assert "Evil" not in text


@pytest.mark.parametrize(
    ("minutes", "dollars", "counted"),
    [
        (3, "0.58", 3),  # the most expensive of the ten test calls
        (1, "0.06", 1),
        (3, None, 3),
        (1, "3.00", 12),  # pages of typed text, sent to the AI again at every reply
        (5, "1.26", 6),
    ],
)
def test_an_expensive_call_uses_up_more_of_the_months_minutes(
    minutes: int, dollars: str | None, counted: int
) -> None:
    assert minutes_to_count(minutes, None if dollars is None else Decimal(dollars)) == counted


async def test_the_months_limit_follows_the_money(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL, seconds=61, dollars=3.0)
    await desk.review()
    assert desk.sql("SELECT minutes FROM demo_calls") == [{"minutes": 12}]
    assert desk.saved()["seconds"] == 61  # the page still shows the real length


# How the call ended


async def test_the_best_job_says_how_the_call_ended(desk: Desk) -> None:
    await desk.start()
    desk.over(tool("find_place", found()), caller("Hi"))
    desk.job("quote")
    desk.job("callback", None, private_property="yes")
    await desk.review()
    assert desk.saved()["outcome"] == "handed_off"
    assert "passed to a person" in desk.messages[0]


async def test_a_vehicle_we_dont_tow_is_turned_away(desk: Desk) -> None:
    await desk.start()
    desk.over(caller("I have an RV."))
    desk.job("callback", None, vehicle_type="rv", reason="Tow")
    await desk.review()
    assert (desk.saved()["outcome"], desk.saved()["score"]) == ("turned_away", 7)


@pytest.mark.parametrize("saves_it", [False, True])
async def test_a_job_the_agent_says_no_to_is_turned_away(desk: Desk, saves_it: bool) -> None:
    await desk.start()
    desk.over(caller("Can you tow my RV?"), agent("We don't tow RVs right now."))
    if saves_it:
        desk.job("callback", None, reason="Tow")
    await desk.review()
    assert (desk.saved()["outcome"], desk.saved()["score"]) == ("turned_away", 7)
    assert "Turned down a job we can't do" in desk.saved()["reasons"]


async def test_a_price_counts_more_than_a_no_after_it(desk: Desk) -> None:
    await desk.start()
    await desk.database.save_quote(CALL, 1, json.dumps(TRIP), 160_00, 0)
    desk.over(caller("What if it was my RV?"), agent("We don't tow RVs right now."))
    await desk.review()
    assert desk.saved()["outcome"] == "quoted"


async def test_a_price_with_no_saved_job_still_counts(desk: Desk) -> None:
    await desk.start()
    await desk.database.save_quote(CALL, 1, json.dumps(TRIP), 160_00, 0)
    assert await desk.database.give_discount(CALL, 1, 160_00, 16_00)
    desk.over(tool("find_place", found()), caller("Too much."))
    desk.web.answer = openai_answer(answers(price=("refused", "Too much.")))
    await desk.review()
    review = desk.saved()
    assert (review["outcome"], review["score"]) == ("quoted", 6 - 2 - 1)
    assert "Tow · Santa Monica → Santa Monica · $144" in desk.messages[0]


async def test_a_price_still_counts_when_the_job_was_saved_without_it(desk: Desk) -> None:
    # The agent saved another drop-off than the priced one, and the caller hung up.
    await desk.start()
    await desk.database.save_quote(CALL, 1, json.dumps(TRIP), 160_00, 0)
    desk.job("callback", None, reason="Tow", pickup_address="3 Made Up Street")
    desk.over(tool("find_place", found()), caller("Never mind."))
    await desk.review()
    assert (desk.saved()["outcome"], desk.saved()["score"]) == ("quoted", 6)


async def test_a_discount_given_after_the_last_save_counts(desk: Desk) -> None:
    await desk.start()
    desk.job("quote")
    await desk.database.save_quote(CALL, 1, json.dumps(TRIP), 160_00, 0)
    assert await desk.database.give_discount(CALL, 1, 160_00, 16_00)
    desk.over(tool("find_place", found()), caller("Bye."))
    await desk.review()
    assert desk.saved()["score"] == 5
    assert "$144" in desk.messages[0] and "$160" not in desk.messages[0]


async def test_a_booked_job_keeps_the_price_it_was_booked_at(desk: Desk) -> None:
    # After the booking, the caller asks what another trip would cost.
    await desk.start()
    desk.job("booked")
    await desk.database.save_quote(CALL, 1, json.dumps(TRIP), 185_00, 0)
    desk.over(*BOOKED_CALL)
    await desk.review()
    assert "booked" in desk.messages[0] and "$160" in desk.messages[0]


async def test_an_odd_judge_never_leaves_a_call_without_a_score(desk: Desk) -> None:
    await desk.start()
    desk.over(*BOOKED_CALL)
    desk.web.answer = {"status": "completed", "output": [None]}
    await desk.review()
    for _ in range(MOST_TRIES):
        desk.later()
        await desk.sweep()
    assert desk.saved()["score"] == 4 and len(desk.messages) == 1


# Giving calls back


async def test_a_browser_call_that_never_connected_is_given_back(desk: Desk) -> None:
    await desk.start(minutes_ago=GIVE_BACK_MINUTES - 2)
    visitor = f"visitor-{CALL}"
    await desk.sweep()
    assert (await visitors.calls_left(desk.database, visitor, "x")).yours == 1
    desk.sql("UPDATE demo_calls SET started_at = datetime('now', '-21 minutes')")
    await desk.sweep()
    left = await visitors.calls_left(desk.database, visitor, "x")
    assert (left.yours, left.demo) == (2, 20)
    assert desk.messages == []


async def test_a_phone_call_that_stays_initiated_is_given_back(desk: Desk) -> None:
    await desk.start(way="phone", minutes_ago=30)
    desk.over(status="initiated", seconds=0, dollars=None)
    await desk.sweep()
    assert desk.sql("SELECT * FROM demo_calls") == []


@pytest.mark.parametrize("did", ["lookup", "job"])
async def test_a_call_that_did_something_is_never_given_back(desk: Desk, did: str) -> None:
    # Even if ElevenLabs says it doesn't know the call.
    await desk.start(minutes_ago=60)
    if did == "lookup":
        assert await desk.database.spend_google("2026-12-21", CALL, "text_search", 5)
    else:
        desk.job("callback", None, vehicle_type="rv")
    await desk.sweep()
    assert len(desk.sql("SELECT * FROM demo_calls")) == 1


# The sweep


async def test_the_sweep_takes_only_calls_that_need_it(desk: Desk) -> None:
    names = {"conv_justnow": 2, "conv_ready1": 10, "conv_ready2": 700, "conv_tooold": 1500}
    for call, minutes in names.items():
        await desk.start(call, minutes_ago=minutes)
        desk.over(*BOOKED_CALL, call=call)
    await desk.sweep()
    done = desk.sql("SELECT conversation_id FROM call_reviews ORDER BY conversation_id")
    assert [row["conversation_id"] for row in done] == ["conv_ready1", "conv_ready2"]


async def test_a_sweep_takes_a_few_calls_at_a_time(desk: Desk) -> None:
    for number in range(7):
        await desk.start(f"conv_call{number}")
        desk.over(*BOOKED_CALL, call=f"conv_call{number}")
    await desk.sweep()
    assert len(desk.sql("SELECT * FROM call_reviews")) == SWEEP_CALLS
    await desk.sweep()
    assert len(desk.sql("SELECT * FROM call_reviews")) == 7


async def test_calls_that_cant_be_read_dont_hold_up_the_others(desk: Desk) -> None:
    await desk.start("conv_older", minutes_ago=60)
    desk.over(*BOOKED_CALL, call="conv_older")
    for number in range(SWEEP_CALLS):  # newer, and enough to fill every sweep
        await desk.start(f"conv_broken{number}")
        desk.web.calls[f"conv_broken{number}"] = {"odd": "shape"}
    for _ in range(200):  # each sweep picks 5 of the 6, so missing it 200 times can't happen
        await desk.sweep()
        if desk.sql("SELECT * FROM call_reviews"):
            break
    assert [row["conversation_id"] for row in desk.sql("SELECT * FROM call_reviews")] == [
        "conv_older"
    ]


async def test_the_months_minutes_count_what_calls_really_lasted(desk: Desk) -> None:
    await desk.start()
    before = await desk.database.count_calls("2026-12-21", "2026-12", "", "", "", 5)
    desk.over(*BOOKED_CALL, seconds=61)
    await desk.review()
    after = await desk.database.count_calls("2026-12-21", "2026-12", "", "", "", 5)
    assert (before.month_minutes, after.month_minutes) == (5, 2)

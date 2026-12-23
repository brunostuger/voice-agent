"""After a call: read it, count its real minutes, score it and tell Slack.

There are two ways in, and both lead to `review_call`:

- ElevenLabs sends a signed report the moment a call is written up (/after-call in app.py).
  The report only says which call is ready; the call itself is always read from ElevenLabs.
- Every 5 minutes a sweep looks for calls with no finished review (`sweep`), in case a
  report never came or a review stopped halfway.

A report can arrive twice, and a sweep can meet a report. So before anything paid runs, a
review claims the call in the database, and only one claim can win. That's how each call
is scored once and posted in Slack once.

The sweep also gives calls back. A browser call is counted when its pass is handed out,
and a phone call when its code is typed, before anyone knows whether it connects. If
ElevenLabs says it never did, the call stops counting against the visitor.
"""

import json
import logging
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from towdemo import budget
from towdemo.board import NO_PRICE, SERVICE_WORDS, job_card
from towdemo.call_record import (
    CallRecord,
    CallRecordError,
    RecordHttp,
    city_near,
    read_call,
    turned_down,
    was_changed,
)
from towdemo.checks import find_mistakes
from towdemo.database import BoardRow, Database, FinishedReview, StartedCall
from towdemo.jobs import BOOKED, QUOTE
from towdemo.judge import JudgeError, JudgeHttp, Judgment, ask_judge
from towdemo.models import SCORE_REASONS, JobCard, ScoreReason
from towdemo.scoring import Outcome, score
from towdemo.slack import CallNews, SlackHttp, message, post

logger = logging.getLogger(__name__)

GIVE_BACK_MINUTES = 20
"""How long a call may take to connect before it's given back. A browser call's pass works
for 15 minutes, so by then it can't start anymore."""
SWEEP_AFTER_MINUTES = 6
"""The sweep leaves newer calls alone: a call lasts up to 5 minutes, and its report comes
seconds later."""
SWEEP_HOURS = 24
"""How far back the sweep looks."""
SWEEP_CALLS = 5
"""The most calls one sweep handles, so a sweep stays well inside the Worker's 1 second of
computing. The next one is only 5 minutes away."""
RETRY_MINUTES = 3
"""A review that hasn't finished after this long has stopped (it takes at most half a
minute), so the call can be claimed again."""
MOST_TRIES = 3
"""How many times a call's review may start. The last try goes ahead without the judge if
the judge still doesn't answer, so a call never waits for OpenAI forever."""
DOLLARS_A_MINUTE = Decimal("0.25")
"""What a normal call costs at most for every started minute (the ten test calls in the README
cost 6 to 19 cents)."""
PHONE_DOLLARS_A_MINUTE = Decimal("0.0085") + Decimal("0.0044")
"""What Twilio charges for every started minute: the call itself, and streaming its sound to
ElevenLabs. From the demo number's own bill, December 2026. Twilio's clock starts while the
caller is still typing the code, so its bill can be a minute (about a cent) higher."""
PHONE_DOLLARS_A_CALL = 2 * Decimal("0.0032")
"""What Twilio charges for the two lines its voice says before the agent answers: asking for
the code and reading it back. From the same bill."""

BEST_FIRST: list[Outcome] = ["booked", "handed_off", "quoted", "turned_away", "no_price"]
"""When a call saved more than one job, the best one says how the call ended."""


class ReviewHttp(RecordHttp, JudgeHttp, SlackHttp, Protocol):
    """The web client a review needs: ElevenLabs, OpenAI and Slack."""


@dataclass(frozen=True)
class ReviewSetup:
    """The keys a review needs. An empty OpenAI or Slack key only skips that part."""

    elevenlabs_key: str
    agent_id: str
    openai_key: str
    slack_url: str


def setup_from(env: Any) -> ReviewSetup:
    """The review's keys, from the Worker's secrets."""
    return ReviewSetup(
        elevenlabs_key=getattr(env, "ELEVENLABS_API_KEY", ""),
        agent_id=getattr(env, "ELEVENLABS_AGENT_ID", ""),
        openai_key=getattr(env, "OPENAI_API_KEY", ""),
        slack_url=getattr(env, "SLACK_WEBHOOK_URL", ""),
    )


async def sweep(database: Database, http: ReviewHttp, setup: ReviewSetup) -> None:
    """Reviews the calls that still need it, one after the other."""
    waiting = await database.calls_to_review(
        SWEEP_AFTER_MINUTES, SWEEP_HOURS, RETRY_MINUTES, MOST_TRIES, SWEEP_CALLS
    )
    for conversation_id in waiting:
        await review_call(database, http, setup, conversation_id)


async def review_call(
    database: Database, http: ReviewHttp, setup: ReviewSetup, conversation_id: str
) -> None:
    """Reviews one call. It never raises: it runs after our answer has gone out, so there's
    nobody to tell. Whatever went wrong is logged, and the sweep tries again."""
    try:
        await _review(database, http, setup, conversation_id)
    except (CallRecordError, JudgeError) as error:
        logger.warning("Review of %s put off: %s", conversation_id, type(error).__name__)
    except Exception:
        logger.exception("Review of %s failed", conversation_id)


async def _review(
    database: Database, http: ReviewHttp, setup: ReviewSetup, conversation_id: str
) -> None:
    started = await database.started_call(conversation_id)
    if started is None:
        # A call our server didn't start (from ElevenLabs' own dashboard, say) or already gave
        # back. It cost money like any other, so it counts in the day's and month's limits. It's
        # written down before anything can fail, so the sweep comes back to it.
        logger.warning("%s wasn't on our list, so it's written down now", conversation_id)
        day = budget.los_angeles_day()
        await database.add_unlisted_call(conversation_id, day, day[:7])
        started = StartedCall("browser", None, 0, False)
    if started.reviewed:
        logger.info("Nothing to review for %s", conversation_id)
        return
    record = await read_call(http, setup.elevenlabs_key, conversation_id)
    if record is None or record.never_connected:
        if started.minutes_ago >= GIVE_BACK_MINUTES and await database.forget_call(
            conversation_id, GIVE_BACK_MINUTES
        ):
            logger.info("Gave back %s: it never connected", conversation_id)
        return
    if record.agent_id != setup.agent_id:
        logger.error("%s was taken by another agent, so it isn't reviewed", conversation_id)
        return
    if not record.is_over:
        return  # still talking, or ElevenLabs is still writing it up: the sweep comes back

    minutes = max(1, math.ceil(record.seconds / 60))
    await database.save_minutes(conversation_id, minutes_to_count(minutes, record.dollars))
    this_try = await database.claim_review(conversation_id, RETRY_MINUTES, MOST_TRIES)
    if this_try is None:
        logger.info("%s is already being reviewed", conversation_id)
        return

    dollars = record.dollars
    if dollars is not None and started.way == "phone":
        dollars += minutes * PHONE_DOLLARS_A_MINUTE + PHONE_DOLLARS_A_CALL
    facts = await call_facts(database, record)
    outcome: str = facts.outcome
    points: int | None = None
    reasons: list[ScoreReason] = []
    if was_changed(record, started.values_key):
        # The visitor changed how the call starts, so it says nothing about the dispatcher.
        outcome = "changed"
    elif not record.caller_lines:
        outcome = "silent"
    else:
        judgment = await _judgment(http, setup.openai_key, record, this_try == MOST_TRIES)
        if judgment and dollars is not None:
            dollars += judgment.dollars
        answers = judgment.answers if judgment else None
        grade = score(facts.outcome, find_mistakes(record), answers, facts.discount)
        points, reasons = grade.points, grade.reasons

    cost = None if dollars is None else int((dollars * 100).quantize(Decimal(1), ROUND_HALF_UP))
    review = FinishedReview(
        outcome, points, SCORE_REASONS.dump_json(reasons).decode(), record.seconds, cost
    )
    if not await database.finish_review(conversation_id, review):
        return
    logger.info("Reviewed %s: %s, score %s", conversation_id, outcome, points)
    news = CallNews(
        conversation_id=conversation_id,
        way=started.way,
        outcome=outcome,
        score=points,
        reasons=reasons,
        seconds=record.seconds,
        cost_cents=cost,
        service=facts.service,
        pickup_city=facts.pickup_city,
        dropoff_city=facts.dropoff_city,
        pays_cents=facts.pays_cents,
    )
    await post(http, setup.slack_url, message(news))


def minutes_to_count(minutes: int, dollars: Decimal | None) -> int:
    """How many of the month's minutes a call uses up: the ones it lasted, or more when it cost
    more than those should. A visitor can make a minute expensive, for example by typing
    pages of text into their own call, so the month's limit follows the money too."""
    return max(minutes, math.ceil((dollars or 0) / DOLLARS_A_MINUTE))


async def _judgment(
    http: ReviewHttp, api_key: str, record: CallRecord, last_try: bool
) -> Judgment | None:
    """The judge's answers, or None to go ahead without them: when there's no OpenAI key, or
    on the last try. Before that, JudgeError stops this review and the sweep tries again."""
    if not api_key:
        logger.error("OPENAI_API_KEY is not set, so calls are scored without the judge")
        return None
    try:
        return await ask_judge(http, api_key, record)
    except JudgeError:
        if last_try:
            return None
        raise


@dataclass(frozen=True)
class CallFacts:
    """How the call ended, from what our own tools saved in the database."""

    outcome: Outcome
    discount: bool = False
    service: str = ""
    pickup_city: str = ""
    dropoff_city: str = ""
    pays_cents: int | None = None


async def call_facts(database: Database, record: CallRecord) -> CallFacts:
    """The best job of the call: a booking wins over a hand-off, a hand-off over a price.
    The first job's newest price comes from get_quote's own copy, because the caller may have
    heard it after the agent's last save. A booked job keeps the price it was booked at."""
    rows = await database.call_jobs(record.conversation_id)
    quote = await database.last_quote(record.conversation_id, 1)
    if quote:
        rows = [row for row in rows if (row.job, row.status) != (1, QUOTE)]
        rows.append(
            BoardRow(
                conversation_id=record.conversation_id,
                started_at="",
                way="",
                code=None,
                job=1,
                status=QUOTE,
                details="{}",
                price_cents=quote.price_cents,
                discount_cents=quote.discount_cents,
                priced_trip=quote.details,
            )
        )
    # The agent saves nothing for a job it turns down, so only the call itself shows it.
    no_price: Outcome = "turned_away" if turned_down(record) else "no_price"
    if not rows:
        return CallFacts(no_price)
    cards = [(row, job_card(row)) for row in rows]
    row, card = min(cards, key=lambda one: BEST_FIRST.index(outcome_of(one[1])))
    outcome = outcome_of(card)
    trip = _json(row.priced_trip) or _json(row.details)
    return CallFacts(
        outcome=no_price if outcome == "no_price" else outcome,
        discount=await database.discount_given(record.conversation_id),
        service=card.service if card.service in SERVICE_WORDS else "",
        pickup_city=city_near(record, trip.get("pickup_lat"), trip.get("pickup_lng")),
        dropoff_city=city_near(record, trip.get("dropoff_lat"), trip.get("dropoff_lng"))
        if card.dropoff
        else "",
        pays_cents=card.you_pay_cents,
    )


def outcome_of(card: JobCard) -> Outcome:
    """How one job ended."""
    if card.status == BOOKED:
        return "booked"
    if card.handoff:
        return "handed_off"
    if card.price_cents is not None:
        return "quoted"
    if card.no_price and card.no_price != NO_PRICE:
        return "turned_away"
    return "no_price"


def _json(saved: str | None) -> dict[str, Any]:
    try:
        found = json.loads(saved or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}

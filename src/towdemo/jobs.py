"""save_call_details: the dispatcher's tool that saves the job at the end of a call.

What it does, in order:
1. Without the call's id nothing can be saved, so the agent is told never to say it's booked.
2. It reads this job's saved price (from get_quote) and this job's earlier save, if any.
3. It merges what the agent sent into the earlier save. A blank never erases anything, a
   placeholder like "unknown" never replaces a real answer, and a note added after the
   booking goes next to the earlier notes instead of replacing them.
4. It decides the job's status: "booked" only when the caller said yes AND get_quote
   priced this very trip in this call (same service, same places). A yes without that is
   not booked: the agent is told to get the price first. A booking never goes back to
   being only a quote.
5. It saves, and tells the agent its next words: the all-set close after a booking, the
   goodbye after anything else, and plain "it didn't save" words when something failed.

Saving the same job twice is safe, so a booking is never made twice. Each call and job is
one row in the `jobs` table, so a repeat fills in the same row. After the booking, a save
that brings a new note or a change is an addition and gets only the goodbye; the booking
saved again without one is a repeat (the agent may not have heard the first answer), so
it gets the same close again.

The caller's phone numbers are never saved whole: only their last 4 digits, enough for
the on-screen text message. The insurance claim number is never saved. Map points outside
the area are left out (they didn't come from find_place), like get_quote does.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from towdemo.database import Database, SavedJob
from towdemo.models import NOT_SAID, SaveDetailsAnswer, SaveDetailsRequest
from towdemo.pricing import TOW_SERVICES
from towdemo.quotes import (
    CALIFORNIA_BOXES,
    CALL_BACK_GOODBYE,
    DONT_KNOW_WORDS,
    IN_THEIR_LANGUAGE,
    LA_COUNTY_BOXES,
    Boxes,
    inside,
)

logger = logging.getLogger(__name__)

COMPANY = "Bruno's Towing"
"""Must match the agent's {{company_name}} value."""

BOOKED, QUOTE, CALLBACK = "booked", "quote", "callback"

SEE_YOU = f"Thanks for calling {COMPANY}. See you in a bit."
"""The goodbye after a booking, said inside end_call."""
TAKE_CARE = f"Thanks for calling {COMPANY}. Take care."
"""The goodbye when the driver calls someone else, not the caller."""
TALK_SOON = f"Thanks for calling {COMPANY}. Talk to you soon."
"""The goodbye when a person will call back to finish the job."""
TROUBLE_SAVING = (
    "I'm sorry, I'm having trouble saving this on my end, so someone from our team "
    "will call you right back to confirm everything."
)
ALL_SET = (
    "Alright [their name], you're all set. Make sure to keep your phone handy so the driver "
    "can call you with updates and when he's arriving. Anything else you want me to put "
    "down on your request?"
)
ALL_SET_UNATTENDED = (
    "Alright [their name], you're all set. Keep your phone handy: our team will give you a "
    "call with the payment link, and the driver heads out as soon as it's paid. Anything "
    "else you want me to put down on your request?"
)

NOT_SAVED_FIELDS = {"conversation_id", "caller_phone", "job", "caller_intent", "insurance_claim"}
"""Never saved: the call's id and job are the row's key, the status says what the
caller wanted, and the caller's own number and an insurance claim number aren't
needed for a demo."""
MAX_NOTES = 1000
SAVE_TRIES = 3
NEARBY_DEGREES = 0.002
"""How far apart (about 200 meters) a booked place may be from the priced one. find_place
gives the same point every time, so anything farther is another place."""


@dataclass(frozen=True)
class Timing:
    booking_seconds: float = 4.0
    """A booking takes at least this long, so the agent's "One moment while I get this
    saved" line is finished, with a short beat after it, before the close arrives."""
    other_seconds: float = 2.0
    """Any other save takes at least this long, for its short "Okay." line."""
    problem_seconds: float = 2.0
    """An answer that something went wrong takes at least this long."""
    tool_seconds: float = 8.0
    """The longest the database may take in all: ElevenLabs waits 20 seconds."""


async def save_call_details(
    request: SaveDetailsRequest, database: Database, timing: Timing | None = None
) -> SaveDetailsAnswer:
    timing = timing or Timing()
    started = time.monotonic()
    try:
        async with asyncio.timeout(timing.tool_seconds):
            answer, wait = await _save(request, database, timing)
    except Exception:
        # The job may have been saved anyway. Saving again is safe: it fills in the same row.
        logger.exception("save_call_details failed")
        answer, wait = _retry_answer(), timing.problem_seconds
    # Never the caller's name or number in the logs.
    logger.info(
        "save_call_details intent=%s job=%s saved=%s status=%s need=%s",
        request.caller_intent,
        request.job or 1,
        answer.saved,
        answer.status,
        answer.need,
    )
    await _wait_until(started + wait)
    if '"' in answer.message_for_agent:
        answer.message_for_agent += IN_THEIR_LANGUAGE
    return answer


async def _save(
    request: SaveDetailsRequest, database: Database, timing: Timing
) -> tuple[SaveDetailsAnswer, float]:
    """The answer, and the least number of seconds it should take."""
    if not request.conversation_id:
        return _not_saved_answer(), timing.problem_seconds

    job = request.job or 1
    quote = await database.last_quote(request.conversation_id, job)
    sent = saved_fields(request)
    for _ in range(SAVE_TRIES):
        before = await database.get_job(request.conversation_id, job)
        if before is None and not sent:
            return _nothing_sent_answer(), timing.problem_seconds
        details = merge(before, sent)
        priced = quote is not None and same_trip(details, json.loads(quote.details))
        status = new_status(before, request.caller_intent, priced)
        if await database.save_job(
            request.conversation_id,
            job,
            before.saves if before else 0,
            status,
            json.dumps(details, sort_keys=True),
            with_price=priced,
        ):
            return _answer(request, before, status, quote is not None, details, timing)
        # Another save of this job landed in between: read it again and merge into that one.
    logger.warning("save_call_details: the job kept changing while saving")
    return _retry_answer(), timing.problem_seconds


# ---------------------------------------------------------------- what gets saved


def saved_fields(request: SaveDetailsRequest) -> dict[str, Any]:
    """What gets saved from this request: only what the agent really said, no phone
    number in full (the last 4 digits are enough for the on-screen text message), and no
    map point outside the area."""
    sent = request.model_dump(exclude=NOT_SAVED_FIELDS, exclude_none=True)
    for name in ("contact_phone", "contact2_phone"):
        digits = sent.pop(name, "")
        if len(digits) >= 4:
            sent[f"{name}_last4"] = digits[-4:]
    _keep_points_inside(sent, "pickup", LA_COUNTY_BOXES)
    _keep_points_inside(sent, "dropoff", CALIFORNIA_BOXES)
    for stop in sent.get("stops") or []:
        _keep_points_inside(stop, "", CALIFORNIA_BOXES)
    if not sent.get("stops"):
        sent.pop("stops", None)
    return {name: value for name, value in sent.items() if value != ""}


def _keep_points_inside(fields: dict[str, Any], place: str, boxes: Boxes) -> None:
    """A map point needs both numbers, inside the area. Otherwise both are left out: it
    didn't come from find_place, and the job card would show it in the wrong place."""
    lat_name, lng_name = (f"{place}_lat", f"{place}_lng") if place else ("lat", "lng")
    lat, lng = fields.get(lat_name), fields.get(lng_name)
    if lat is None or lng is None or not inside(lat, lng, boxes):
        fields.pop(lat_name, None)
        fields.pop(lng_name, None)


def is_placeholder(value: Any) -> bool:
    """A word for "nothing here" or "don't know" ("unknown", "N/A", "not sure")."""
    if not isinstance(value, str):
        return False
    said = value.strip().lower().rstrip(".!? ")
    return said in NOT_SAID or said in DONT_KNOW_WORDS


def merge(before: SavedJob | None, sent: dict[str, Any]) -> dict[str, Any]:
    """This save merged into the job's earlier save."""
    old: dict[str, Any] = json.loads(before.details) if before else {}
    details = dict(old)
    for name, value in sent.items():
        if is_placeholder(value) and name in old and not is_placeholder(old[name]):
            continue  # "unknown" never replaces a real answer, it only fills a gap.
        details[name] = value

    old_notes, new_notes = old.get("special_notes", ""), sent.get("special_notes", "")
    if before is not None and before.status == BOOKED and old_notes and new_notes:
        # After the booking, a note is something more for the driver: keep both, once each.
        if new_notes in old_notes:
            details["special_notes"] = old_notes
        elif old_notes not in new_notes:
            details["special_notes"] = f"{old_notes}; {new_notes}"[:MAX_NOTES]
    return details


def same_trip(job: dict[str, Any], priced: dict[str, Any]) -> bool:
    """Whether get_quote priced this trip: the same service, and the same places where both
    have them. A tow and a crash tow count as the same service (only the extras differ)."""
    service, priced_service = job.get("reason"), priced.get("reason")
    both_tows = service in TOW_SERVICES and priced_service in TOW_SERVICES
    if service and priced_service and service != priced_service and not both_tows:
        return False
    for place in ("pickup", "dropoff"):
        here = _point(job, place)
        there = _point(priced, place)
        if here is None or there is None:
            continue
        if any(abs(a - b) > NEARBY_DEGREES for a, b in zip(here, there, strict=True)):
            return False
    return True


def _point(fields: dict[str, Any], place: str) -> tuple[float, float] | None:
    lat, lng = fields.get(f"{place}_lat"), fields.get(f"{place}_lng")
    if isinstance(lat, int | float) and isinstance(lng, int | float):
        return float(lat), float(lng)
    return None


def new_status(before: SavedJob | None, intent: str, priced: bool) -> str:
    """Booked only with a yes and a price for this trip. A booking stays a booking, whatever
    is saved after it, and a kept price never drops back to a call-back."""
    if before is not None and before.status == BOOKED:
        return BOOKED
    if intent == "book" and priced:
        return BOOKED
    if priced or (before is not None and before.status == QUOTE):
        return QUOTE
    return CALLBACK


# ---------------------------------------------------------------- what the agent says next


def _answer(
    request: SaveDetailsRequest,
    before: SavedJob | None,
    status: str,
    has_quote: bool,
    details: dict[str, Any],
    timing: Timing,
) -> tuple[SaveDetailsAnswer, float]:
    goodbye = TAKE_CARE if details.get("driver_calls") == "other" else SEE_YOU
    booked_before = before is not None and before.status == BOOKED

    if booked_before and request.change_asked:
        line = f"Got it. The office will call you right back about that change. {goodbye}"
        return _saved(status, f'It\'s added. Now say inside end_call: "{line}"'), (
            timing.other_seconds
        )

    if request.caller_intent in {"cancel", "change", "status"}:
        return _saved(
            status,
            "Nothing was cancelled or changed: this demo line only sets up new jobs. Say: "
            '"This is a demo line, so I can only set up new jobs." Then go on as your '
            "steps say.",
        ), timing.other_seconds

    if before is not None and booked_before:
        if request.caller_intent == "book" and not _new_note(before, request):
            # The booking again, with no new note: the agent may not have heard the first
            # answer (a dropped or slow reply), so the caller may not have heard the close.
            return _booked_answer(request, details), timing.booking_seconds
        return _saved(
            status,
            "It's added to the booking. Now say only the goodbye, inside end_call: "
            f'"{goodbye}" Never the all-set line again.',
        ), timing.other_seconds

    if status == BOOKED:
        return _booked_answer(request, details), timing.booking_seconds

    if request.caller_intent == "book":
        return _not_booked_answer(status, other_trip=has_quote), timing.other_seconds

    if request.caller_intent == "quote":
        line = CALL_BACK_GOODBYE if status == QUOTE else TALK_SOON
        return _saved(status, f'Saved. Now say the goodbye inside end_call: "{line}"'), (
            timing.other_seconds
        )

    return _saved(status, "Saved. Go on as your steps say."), timing.other_seconds


def _new_note(before: SavedJob, request: SaveDetailsRequest) -> bool:
    """Whether this save brings a note the job doesn't have yet."""
    note = request.special_notes.strip()
    old_notes = str(json.loads(before.details).get("special_notes", ""))
    return bool(note) and not is_placeholder(note) and note not in old_notes


def _booked_answer(request: SaveDetailsRequest, details: dict[str, Any]) -> SaveDetailsAnswer:
    goodbye = TAKE_CARE if details.get("driver_calls") == "other" else SEE_YOU
    if (request.job or 1) > 1:
        return _saved(
            BOOKED,
            "It's booked. Say only: \"Alright [their name], you're all set on that one too.\" "
            "No question and no end_call, then go on as your steps say.",
        )
    close = ALL_SET_UNATTENDED if details.get("unattended") == "yes" else ALL_SET
    return _saved(
        BOOKED,
        f'It\'s booked. Now say, as a plain reply with no tool: "{close}" and wait for their '
        f'answer. Nothing to add: say inside end_call: "{goodbye}" Something to add for the '
        "driver: use save_call_details again with only that in special_notes. They want to "
        "change the tow itself: use save_call_details again with change_asked true and the "
        "change in special_notes. Never say the all-set line twice.",
    )


def _not_booked_answer(status: str, other_trip: bool) -> SaveDetailsAnswer:
    """A yes, but get_quote never priced this trip in this call."""
    if other_trip:
        why = (
            "Not booked: the price you gave was for a different trip or service than this one, "
            "so never tell them it's booked or that they're all set yet. Get the price for "
            "this job with get_quote (not as a what-if), say it, and after their yes use "
            "save_call_details again."
        )
        return SaveDetailsAnswer(
            ok=False, saved=True, status=status, need="requote", message_for_agent=why
        )
    return SaveDetailsAnswer(
        ok=False,
        saved=True,
        status=status,
        need="quote",
        message_for_agent=(
            "Not booked: get_quote gave no price for this job in this call, so never tell "
            "them it's booked or that they're all set. If they still want it done, get the "
            "price with get_quote, then use save_call_details again. If no price can be "
            "given, say: \"I've passed this to our team, and they'll call you right back "
            f'to finish setting it up." and then inside end_call: "{TALK_SOON}"'
        ),
    )


def _saved(status: str, message: str) -> SaveDetailsAnswer:
    return SaveDetailsAnswer(ok=True, saved=True, status=status, message_for_agent=message)


def _not_saved_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=False,
        saved=False,
        need="call_id",
        message_for_agent=(
            "Nothing could be saved for this call, so never tell them it's booked or that "
            f'they\'re all set. Say: "{TROUBLE_SAVING}" and then inside end_call: "{TALK_SOON}"'
        ),
    )


def _nothing_sent_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=False,
        saved=False,
        need="details",
        message_for_agent=(
            "Nothing was saved, because the save had no details in it, so never tell them "
            "it's booked or that they're all set. Use save_call_details again with "
            "everything you know about the job, in one save."
        ),
    )


def _retry_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=False,
        saved=False,
        need="retry",
        message_for_agent=(
            "It didn't save, so don't tell them it's booked or that they're all set yet. Use "
            "save_call_details once more with the same details (saving twice is safe). If it "
            f'fails again, say: "{TROUBLE_SAVING}" and then inside end_call: "{TALK_SOON}"'
        ),
    )


async def _wait_until(moment: float) -> None:
    remaining = moment - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(remaining)

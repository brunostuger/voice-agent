"""save_call_details: the dispatcher's tool that saves the job at the end of a call.

What it does, in order:
1. Without the call's id nothing can be saved, so the agent is told never to say it's booked.
   A cancel, a change or a "where's my driver" saves nothing: this demo line only sets up
   new jobs.
2. It reads this job's saved price (from get_quote) and this job's earlier save, if any.
3. Before the booking, it merges what the agent sent into the earlier save. A blank never
   erases anything, a placeholder like "unknown" never replaces a real answer, and a new
   address without its own map point drops the old point.
4. It books the job only when the caller said yes AND get_quote priced this very trip in
   this call (same service, same places). A yes without that is not booked: the agent is
   told to get the price first. The booked job keeps a copy of exactly what was priced.
5. Once booked, a job is frozen. Later saves can only add a note for the driver or ask the
   office to call back about a change, never change the trip or its price.
6. It tells the agent its next words: the all-set close after a booking, the goodbye after
   anything else, and plain "it didn't save" words when something failed.

Saving the same job twice is safe, so a booking is never made twice. Each call and job is
one row in the `jobs` table, so a repeat fills in the same row. The booking saved again
with no new note is a repeat (the agent may not have heard the first answer), so it gets
the same close again.

The caller's phone numbers are never saved whole: only their last 4 digits, enough for
the on-screen text message. The insurance claim number is never saved. Map points outside
the area are left out (they didn't come from find_place), like get_quote does.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from towdemo.database import Database, SavedJob, SavedQuote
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
OTHER_BOOKINGS = {"cancel", "change", "status"}
"""What callers ask about a booking they already have. The demo line only sets up new jobs."""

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
NOTE_BREAK = "; "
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


@dataclass(frozen=True)
class Plan:
    """What one save writes, and what the agent is told."""

    answer: SaveDetailsAnswer
    wait: float
    details: dict[str, Any] | None = None
    """The job's details after this save, or None to write nothing."""
    status: str = CALLBACK
    with_price: bool = False
    """Copy the price and what was priced from get_quote's saved quote."""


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
    if request.caller_intent in OTHER_BOOKINGS and not request.change_asked:
        return _demo_only_answer(), timing.other_seconds

    job = request.job or 1
    quote = await database.last_quote(request.conversation_id, job)
    sent = saved_fields(request)
    for _ in range(SAVE_TRIES):
        before = await database.get_job(request.conversation_id, job)
        if before is None and not sent:
            return _nothing_sent_answer(), timing.problem_seconds
        if before is not None and before.status == BOOKED:
            plan = _after_booking(request, before, sent, timing)
        else:
            plan = _before_booking(request, before, sent, quote, timing)
        if plan.details is None:
            return plan.answer, plan.wait
        if await database.save_job(
            request.conversation_id,
            job,
            before.saves if before else 0,
            plan.status,
            json.dumps(plan.details, sort_keys=True),
            with_price=plan.with_price,
        ):
            return plan.answer, plan.wait
        # Another save of this job landed in between: read it again and merge into that one.
    logger.warning("save_call_details: the job kept changing while saving")
    return _retry_answer(), timing.problem_seconds


# ---------------------------------------------------------------- before and after the booking


def _before_booking(
    request: SaveDetailsRequest,
    before: SavedJob | None,
    sent: dict[str, Any],
    quote: SavedQuote | None,
    timing: Timing,
) -> Plan:
    details = merge(before, sent)
    priced = quote is not None and same_trip(details, json.loads(quote.details))
    if request.caller_intent == "book" and priced:
        return Plan(_booked_answer(request, details), timing.booking_seconds, details, BOOKED, True)
    # A kept price never drops back to a call-back.
    status = QUOTE if priced or (before is not None and before.status == QUOTE) else CALLBACK
    if request.caller_intent == "book":
        answer = _not_booked_answer(status, other_trip=quote is not None)
    elif request.caller_intent == "quote":
        line = CALL_BACK_GOODBYE if status == QUOTE else TALK_SOON
        answer = _saved(status, f'Saved. Now say the goodbye inside end_call: "{line}"')
    elif request.caller_intent == "other":
        answer = _saved(status, "Saved. Go on as your steps say.")
    else:
        answer = _saved(
            status,
            "Saved, but not as a booking, so never tell them it's booked or that they're all "
            "set. If they said yes to the price, use save_call_details again with "
            'caller_intent "book".',
        )
    return Plan(answer, timing.other_seconds, details, status, priced)


def _after_booking(
    request: SaveDetailsRequest, before: SavedJob, sent: dict[str, Any], timing: Timing
) -> Plan:
    """A booked job is frozen: only a note for the driver, or a change for the office to call
    back about, is added. The trip, the price and everything else stay as booked."""
    old = json.loads(before.details)
    details = {**old, "special_notes": add_note(old.get("special_notes", ""), sent)}
    if not details["special_notes"]:
        del details["special_notes"]
    new_note = details.get("special_notes") != old.get("special_notes")
    goodbye = TAKE_CARE if old.get("driver_calls") == "other" else SEE_YOU

    if request.change_asked:
        details["change_asked"] = True
        line = f"Got it. The office will call you right back about that change. {goodbye}"
        answer = _saved(BOOKED, f'It\'s noted for the office. Now say inside end_call: "{line}"')
        return Plan(answer, timing.other_seconds, details, BOOKED)

    booked_trip = json.loads(before.priced_trip) if before.priced_trip else old
    if request.caller_intent == "book" and not same_trip(sent, booked_trip):
        # Another trip: most likely a second job sent without job 2. Nothing is written,
        # so the booked job stays as it is.
        return Plan(_another_job_answer(), timing.other_seconds)
    if request.caller_intent == "book" and not new_note:
        # The booking again, with no new note: the agent may not have heard the first
        # answer (a dropped or slow reply), so the caller may not have heard the close.
        return Plan(_booked_answer(request, old), timing.booking_seconds, details, BOOKED)
    answer = _saved(
        BOOKED,
        "It's added to the booking. Now say only the goodbye, inside end_call: "
        f'"{goodbye}" Never the all-set line again.',
    )
    return Plan(answer, timing.other_seconds, details, BOOKED)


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
    calling_from = re.sub(r"\D", "", request.caller_phone)
    if "contact_phone_last4" not in sent and len(calling_from) >= 4:
        # On a phone call the caller may only say "this number": the one they call from.
        sent["contact_phone_last4"] = calling_from[-4:]
    _keep_points_inside(sent, "pickup", LA_COUNTY_BOXES)
    _keep_points_inside(sent, "dropoff", CALIFORNIA_BOXES)
    for stop in sent.get("stops") or []:
        _keep_points_inside(stop, "", CALIFORNIA_BOXES)
    if not sent.get("stops"):
        sent.pop("stops", None)
    if is_placeholder(sent.get("special_notes")):
        sent.pop("special_notes", None)  # "none" is no note for the driver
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
    """This save merged into the job's earlier save (before it is booked)."""
    old: dict[str, Any] = json.loads(before.details) if before else {}
    details = dict(old)
    for name, value in sent.items():
        if is_placeholder(value) and name in old and not is_placeholder(old[name]):
            continue  # "unknown" never replaces a real answer, it only fills a gap.
        details[name] = value
    for place in ("pickup", "dropoff"):
        # A new address without its own map point must not keep the old place's point.
        address = sent.get(f"{place}_address")
        if address and address != old.get(f"{place}_address") and f"{place}_lat" not in sent:
            details.pop(f"{place}_lat", None)
            details.pop(f"{place}_lng", None)
    return details


def add_note(old_notes: str, sent: dict[str, Any]) -> str:
    """After the booking, a note is something more for the driver: added next to the
    earlier ones, once. A note that already holds all the earlier ones replaces them."""
    note = str(sent.get("special_notes", "")).strip()
    if not note or note == old_notes or note in old_notes.split(NOTE_BREAK):
        return old_notes
    if old_notes and old_notes in note:
        return note
    return (f"{old_notes}{NOTE_BREAK}{note}" if old_notes else note)[:MAX_NOTES]


# ---------------------------------------------------------------- is it the trip that was priced?


def same_trip(job: dict[str, Any], priced: dict[str, Any]) -> bool:
    """Whether get_quote priced this trip: the same service, and the same places (by map
    point, or by address when the job has no point). A tow and a crash tow count as the
    same service: only the extras differ. Anything the job doesn't say isn't compared."""
    service, priced_service = job.get("reason"), priced.get("reason")
    both_tows = service in TOW_SERVICES and priced_service in TOW_SERVICES
    if service and priced_service and service != priced_service and not both_tows:
        return False
    for place in ("pickup", "dropoff"):
        if not _same_place(job, priced, place):
            return False
    if "stops" in job:
        stops, priced_stops = job["stops"], priced.get("stops") or []
        if len(stops) != len(priced_stops):
            return False
        return all(_same_place(a, b, "") for a, b in zip(stops, priced_stops, strict=True))
    return True


def _same_place(job: dict[str, Any], priced: dict[str, Any], place: str) -> bool:
    prefix = f"{place}_" if place else ""
    here, there = _point(job, prefix), _point(priced, prefix)
    if here is not None and there is not None:
        return all(abs(a - b) <= NEARBY_DEGREES for a, b in zip(here, there, strict=True))
    if here is None:
        said, priced_said = _plain_address(job, prefix), _plain_address(priced, prefix)
        return not said or not priced_said or said == priced_said
    return True


def _point(fields: dict[str, Any], prefix: str) -> tuple[float, float] | None:
    lat, lng = fields.get(f"{prefix}lat"), fields.get(f"{prefix}lng")
    if isinstance(lat, int | float) and isinstance(lng, int | float):
        return float(lat), float(lng)
    return None


def _plain_address(fields: dict[str, Any], prefix: str) -> str:
    """The address with only its letters and digits, so "Dodger Stadium." and "dodger
    stadium" count as the same."""
    return re.sub(r"[^a-z0-9]", "", str(fields.get(f"{prefix}address", "")).lower())


# ---------------------------------------------------------------- what the agent says next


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
        return SaveDetailsAnswer(
            ok=False,
            saved=True,
            status=status,
            need="requote",
            message_for_agent=(
                "Not booked: this isn't the trip get_quote priced (the service or a place "
                "changed), so never tell them it's booked or that they're all set yet. Get the "
                "price for this trip with get_quote (not as a what-if), say it, and after their "
                "yes use save_call_details again, with each place's latitude and longitude "
                "exactly as find_place gave them."
            ),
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


def _another_job_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=False,
        saved=False,
        status=BOOKED,
        need="job2",
        message_for_agent=(
            "Nothing was saved: this is a different trip from the one already booked, which "
            "stays as it is. If it's a second job, get its price with get_quote using job 2, "
            "and after their yes save it with save_call_details and job 2. Never tell them the "
            "second one is booked before that."
        ),
    )


def _demo_only_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=True,
        saved=False,
        message_for_agent=(
            "Nothing was cancelled or changed: this demo line only sets up new jobs. Say: "
            '"This is a demo line, so I can only set up new jobs." Then go on as your '
            "steps say."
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

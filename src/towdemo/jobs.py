"""save_call_details: the dispatcher's tool that saves the job at the end of a call.

What it does, in order:
1. Without the call's id nothing can be saved, so the agent is told never to say it's booked.
   A cancel, a change or a "where's my driver" about a job that isn't booked in this call
   saves nothing: this demo line only sets up new jobs.
2. It reads this job's saved price (from get_quote) and this job's earlier save, if any.
3. Before the booking, it merges what the agent sent into the earlier save. A blank never
   erases anything, a placeholder like "unknown" never replaces a real answer, and a new
   address without its own map point drops the old point.
4. It books the job only when the caller said yes AND get_quote priced this very trip in
   this call (same service, same places). A yes without that is not booked: the agent is
   told to get the price first. The booked job keeps a copy of exactly what was priced.
   A booking also needs a whole number the driver can call: one the caller said, one they
   gave for an earlier job in this call, or the number a phone call comes from. When the
   driver calls someone else, it needs that person's number. A browser call has no number
   of its own, so the agent is told to ask for it, and a number said without its area
   code is asked for again.
5. Once booked, the trip and its price are frozen. Later saves can add a note for the
   driver, details that don't change the trip (a second phone number, where the keys
   are), or ask the office to call back about a change. A number said without its area
   code is asked for again here too.
6. It tells the agent its next words: the all-set close after a booking, the goodbye after
   anything else, and plain "it didn't save" words when something failed.

Saving the same job twice is safe, so a booking is never made twice. Each call and job is
one row in the `jobs` table, so a repeat fills in the same row. The same booking sent again
right after it was saved means the agent never got the first answer, so it gets the close
again; later, it only gets the goodbye.

The caller's phone numbers are never saved whole: only their last 4 digits, enough for
the on-screen text message, and only for a whole number (10 digits or more, area code
included). A number inside a note or any other text ("call my wife at 310-555-0222") is cut
to its last 4 digits too, except in an address, a date or a vehicle (see SAVED_AS_SAID in
numbers.py). The insurance claim number is never saved. Map points outside the area are left
out (they didn't come from find_place), like get_quote does.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from towdemo.database import Database, PriceUpdate, SavedJob, SavedQuote
from towdemo.models import NOT_SAID, SaveDetailsAnswer, SaveDetailsRequest
from towdemo.numbers import hide_in_fields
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

COMPANY = "BSV Towing"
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
NOT_BOOKED = (
    "Saved, but not as a booking, so never tell them it's booked or that they're all set. "
    'If they said yes to the price, use save_call_details again with caller_intent "book".'
)

NOT_SAVED_FIELDS = {"conversation_id", "caller_phone", "job", "caller_intent", "insurance_claim"}
"""Never saved: the call's id and job are the row's key, the status says what the
caller wanted, and the caller's own number and an insurance claim number aren't
needed for a demo."""
TRIP_FIELDS = {
    "reason",
    "scheduled_at",
    "pickup_address",
    "pickup_lat",
    "pickup_lng",
    "dropoff_address",
    "dropoff_lat",
    "dropoff_lng",
    "stops",
    "vehicle_year",
    "vehicle_make",
    "vehicle_model",
    "vehicle_type",
    "length_ft",
    "vehicle_issue",
    "neutral",
    "drivable",
    "needs_winching",
    "has_usable_spare",
    "insurance_full_coverage",
    "fuel_choice",
    "private_property",
    "unattended",
}
"""What changes the trip, its price or how it's paid. Frozen once the job is booked."""
MAX_NOTES = 1000
NOTE_BREAK = "; "
SAVE_TRIES = 3
NEARBY_DEGREES = 0.002
"""How far apart (about 200 meters) a booked place may be from the priced one. find_place
gives the same point every time, so anything farther is another place."""
PHONE_DIGITS = 10
"""A whole phone number, area code included (310 555 0147). Anything shorter isn't saved."""
NUMBER_FIELDS = ("contact_phone_last4", "contact2_phone_last4")
REPEAT_SECONDS = 12
"""The same booking sent again this soon after it was saved means the agent never got the
first answer: speaking the close alone takes longer, before the caller even answers."""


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
    price: PriceUpdate = "none"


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
    earlier = await _earlier_number(database, request.conversation_id, job)
    for _ in range(SAVE_TRIES):
        before = await database.get_job(request.conversation_id, job)
        booked = before is not None and before.status == BOOKED
        if not booked and request.caller_intent in OTHER_BOOKINGS:
            return _demo_only_answer(), timing.other_seconds  # a change, with nothing booked
        if before is None and not sent:
            return _nothing_sent_answer(), timing.problem_seconds
        if before is not None and booked:
            plan = _after_booking(request, before, sent, timing)
        else:
            plan = _before_booking(request, before, sent, quote, timing, earlier)
        if plan.details is None:
            return plan.answer, plan.wait
        if await database.save_job(
            request.conversation_id,
            job,
            before.saves if before else 0,
            plan.status,
            json.dumps(plan.details, sort_keys=True),
            price=plan.price,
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
    earlier: str | None = None,
) -> Plan:
    """`earlier`: the last 4 digits of the number the caller gave for an earlier job in
    this call, if any."""
    # change_asked only means something after a booking: then the office calls back.
    details = merge(before, {k: v for k, v in sent.items() if k != "change_asked"})
    _fill_number(details, request, earlier)
    priced = quote is not None and same_trip(details, json.loads(quote.details))
    price: PriceUpdate = "from_quote" if priced else "none"
    if request.caller_intent == "book" and priced:
        no_number = _no_number_answer(request, details)
        if no_number:
            # The price and details are kept; it's booked once the number comes. The answer
            # waits like a booking, for the agent's "One moment while I get this saved" line.
            return Plan(no_number, timing.booking_seconds, details, QUOTE, price)
        answer = _booked_answer(request, details)
        return Plan(answer, timing.booking_seconds, details, BOOKED, price)
    status = QUOTE if priced else CALLBACK
    if request.caller_intent == "book":
        answer = _not_booked_answer(status, other_trip=quote is not None)
    elif request.caller_intent == "quote":
        line = CALL_BACK_GOODBYE if priced else TALK_SOON
        answer = _saved(status, f'Saved. Now say the goodbye inside end_call: "{line}"')
    else:
        answer = _saved(status, NOT_BOOKED)
    return Plan(answer, timing.other_seconds, details, status, price)


def _after_booking(
    request: SaveDetailsRequest, before: SavedJob, sent: dict[str, Any], timing: Timing
) -> Plan:
    """The trip and its price stay as booked. A note for the driver, details that don't
    change the trip, or a change for the office to call back about can still be added."""
    old = json.loads(before.details)
    booked_trip = json.loads(before.priced_trip) if before.priced_trip else old
    asking_to_book = request.caller_intent == "book" and not request.change_asked
    if asking_to_book and another_job(sent, booked_trip, old):
        # Most likely a second job sent without job 2. Nothing is written.
        return Plan(_another_job_answer(), timing.other_seconds)

    late = {k: v for k, v in sent.items() if k not in TRIP_FIELDS | {"special_notes"}}
    details = merge(before, late)
    notes = add_note(old.get("special_notes", ""), sent.get("special_notes", ""))
    if notes:
        details["special_notes"] = notes
    goodbye = TAKE_CARE if details.get("driver_calls") == "other" else SEE_YOU

    if request.change_asked:
        details["change_asked"] = True
        line = f"Got it. The office will call you right back about that change. {goodbye}"
        answer = _saved(BOOKED, f'It\'s noted for the office. Now say inside end_call: "{line}"')
        return Plan(answer, timing.other_seconds, details, BOOKED, "keep")
    short = _short_number(request)
    if short:
        field, count = short
        answer = _saved(
            BOOKED,
            f"The rest is saved, but not the number. {_too_short(count)} Then use "
            f'save_call_details again with caller_intent "other" and only that number, in '
            f"{field}. If they'd rather not, say only the goodbye, inside end_call: "
            f'"{goodbye}"',
        )
        return Plan(answer, timing.other_seconds, details, BOOKED, "keep")
    new_number = any(sent.get(k) not in (None, old.get(k)) for k in NUMBER_FIELDS)
    if asking_to_book and before.seconds_since_save < REPEAT_SECONDS and not new_number:
        # The booking again right away: the agent never got the first answer, so the
        # caller hasn't heard the close yet. Anything new that doesn't change the trip is
        # still added. A number the booking didn't have means it's a correction, not that.
        answer = _booked_answer(request, details)
        return Plan(answer, timing.booking_seconds, details, BOOKED, "keep")
    if details != old:
        answer = _saved(
            BOOKED,
            "It's added to the booking. If they also asked a question, answer it in a few words "
            'and ask "Anything else?" first. If not, say only the goodbye, inside end_call: '
            f'"{goodbye}" Never the all-set line again.',
        )
        return Plan(answer, timing.other_seconds, details, BOOKED, "keep")
    answer = _saved(
        BOOKED,
        "Nothing new to add: it's already booked as it was. Now say only the goodbye, inside "
        f'end_call: "{goodbye}" Never the all-set line again.',
    )
    return Plan(answer, timing.other_seconds, details, BOOKED, "keep")


# ---------------------------------------------------------------- what gets saved


def saved_fields(request: SaveDetailsRequest) -> dict[str, Any]:
    """What gets saved from this request: only what the agent really said, no phone
    number in full (the last 4 digits are enough for the on-screen text message), and no
    map point outside the area."""
    sent = request.model_dump(exclude=NOT_SAVED_FIELDS, exclude_none=True)
    for name in ("contact_phone", "contact2_phone"):
        digits = sent.pop(name, "")
        if len(digits) >= PHONE_DIGITS:
            sent[f"{name}_last4"] = digits[-4:]
    sent = hide_in_fields(sent)
    _keep_points_inside(sent, "pickup", LA_COUNTY_BOXES)
    _keep_points_inside(sent, "dropoff", CALIFORNIA_BOXES)
    for stop in sent.get("stops") or []:
        _keep_points_inside(stop, "", CALIFORNIA_BOXES)
    if is_placeholder(sent.get("special_notes")):
        sent.pop("special_notes", None)  # "none" is no note for the driver
    # An empty stops list stays: it says there are no stops (anymore).
    return {name: value for name, value in sent.items() if value != ""}


def _fill_number(details: dict[str, Any], request: SaveDetailsRequest, earlier: str | None) -> None:
    """When no number was said for this job, the caller's number from an earlier job in this
    call fills the gap, or else, on a phone call, the number they call from (the caller may
    only say "this number"). A filled number never counts as something sent, and a number
    said without its area code is never replaced: the agent asks for it again."""
    if "contact_phone_last4" in details or request.contact_phone:
        return
    if earlier:
        details["contact_phone_last4"] = earlier
    elif has_caller_number(request):
        details["contact_phone_last4"] = re.sub(r"\D", "", request.caller_phone)[-4:]


def has_caller_number(request: SaveDetailsRequest) -> bool:
    """Whether this call comes with a whole number of its own (a phone call). A browser
    call has none, and a hidden caller id isn't a whole number."""
    return len(re.sub(r"\D", "", request.caller_phone)) >= PHONE_DIGITS


def has_number(details: dict[str, Any]) -> bool:
    """Whether the job has a number the driver can call: the caller's or the other contact's."""
    return any(details.get(name) for name in NUMBER_FIELDS)


def _short_number(request: SaveDetailsRequest) -> tuple[str, int] | None:
    """A number sent in this save that isn't whole (no area code): its field and how many
    digits it has. It isn't saved, so the agent must ask for it again."""
    for field in ("contact_phone", "contact2_phone"):
        digits: str = getattr(request, field)
        if 0 < len(digits) < PHONE_DIGITS:
            return field, len(digits)
    return None


async def _earlier_number(database: Database, conversation_id: str, job: int) -> str | None:
    """A second job in the same call is for the same caller: the last 4 digits of the
    caller's own number from the latest earlier job that has one (never the other
    contact's)."""
    for earlier in range(job - 1, 0, -1):  # the newest first
        saved = await database.get_job(conversation_id, earlier)
        if saved is not None:
            last4 = json.loads(saved.details).get("contact_phone_last4")
            if last4:
                return str(last4)
    return None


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
    for place in ("pickup", "dropoff"):
        # A new address without its own map point must not keep the old place's point.
        changed = details.get(f"{place}_address") != old.get(f"{place}_address")
        if changed and f"{place}_lat" not in sent:
            details.pop(f"{place}_lat", None)
            details.pop(f"{place}_lng", None)
    return details


def add_note(old_notes: str, note: str) -> str:
    """After the booking, a note is something more for the driver: added next to the
    earlier ones, once. A note that already holds all the earlier ones replaces them. When
    the notes get too long, the oldest words are the ones cut."""
    note = note.strip()
    if not note or note == old_notes or note in old_notes.split(NOTE_BREAK):
        return old_notes
    if old_notes and old_notes in note:
        return note[-MAX_NOTES:]
    return (f"{old_notes}{NOTE_BREAK}{note}" if old_notes else note)[-MAX_NOTES:]


# ---------------------------------------------------------------- is it the trip that was priced?


def same_trip(job: dict[str, Any], priced: dict[str, Any]) -> bool:
    """Whether get_quote priced this trip: the same service, and the same places (by map
    point, or by address when the job has no point). A tow and a crash tow count as the
    same service: only the extras differ. Anything the job doesn't say isn't compared."""
    if not _same_service(job, priced):
        return False
    for place in ("pickup", "dropoff"):
        if not _same_place(job, priced, place):
            return False
    is_tow = (job.get("reason") or priced.get("reason")) in TOW_SERVICES
    if "stops" in job and is_tow:  # stops only change a tow's price
        stops, priced_stops = job["stops"], priced.get("stops") or []
        if len(stops) != len(priced_stops):
            return False
        return all(_same_place(a, b, "") for a, b in zip(stops, priced_stops, strict=True))
    return True


def another_job(sent: dict[str, Any], booked_trip: dict[str, Any], booked: dict[str, Any]) -> bool:
    """Clear proof that a save after the booking is about a different job: another service,
    a place whose map point is far from the booked one, or another make or model."""
    if not _same_service(sent, booked_trip):
        return True
    for place in ("pickup", "dropoff"):
        here, there = _point(sent, f"{place}_"), _point(booked_trip, f"{place}_")
        if here and there and not _near(here, there):
            return True
    for name in ("vehicle_make", "vehicle_model"):
        said, booked_said = _plain(sent.get(name)), _plain(booked.get(name))
        if said and booked_said and said != booked_said:
            return True
    return False


def _same_service(job: dict[str, Any], priced: dict[str, Any]) -> bool:
    service, priced_service = job.get("reason"), priced.get("reason")
    both_tows = service in TOW_SERVICES and priced_service in TOW_SERVICES
    return not service or not priced_service or service == priced_service or both_tows


def _same_place(job: dict[str, Any], priced: dict[str, Any], place: str) -> bool:
    prefix = f"{place}_" if place else ""
    here, there = _point(job, prefix), _point(priced, prefix)
    if here is not None and there is not None:
        return _near(here, there)
    if here is None:
        said = _plain(job.get(f"{prefix}address"))
        priced_said = _plain(priced.get(f"{prefix}address"))
        return not said or not priced_said or said == priced_said
    return True


def _point(fields: dict[str, Any], prefix: str) -> tuple[float, float] | None:
    lat, lng = fields.get(f"{prefix}lat"), fields.get(f"{prefix}lng")
    if isinstance(lat, int | float) and isinstance(lng, int | float):
        return float(lat), float(lng)
    return None


def _near(here: tuple[float, float], there: tuple[float, float]) -> bool:
    return all(abs(a - b) <= NEARBY_DEGREES for a, b in zip(here, there, strict=True))


def _plain(value: Any) -> str:
    """Only the letters and digits, so "Dodger Stadium." and "dodger stadium" count as the
    same. A placeholder like "unknown" counts as nothing said."""
    if value is None or is_placeholder(value):
        return ""
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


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
        'driver, also when they ask for it ("Can you tell him to call me?"): use '
        "save_call_details again with only that in special_notes. They want to change the tow "
        'itself ("Can you take it to Glendale instead?"): use save_call_details again with '
        "change_asked true and the change in special_notes. Any other question, even right after "
        '"no" or "that\'s it" ("No, that\'s it. How long will he be?"): answer it in a few words '
        'and ask "Anything else?", with no goodbye and no end_call in that reply. Never say the '
        "all-set line twice.",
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
                "Not booked: this isn't the trip get_quote priced (the service, a place or a "
                "stop changed), so never tell them it's booked or that they're all set yet. "
                "Get the price for this trip with get_quote (not as a what-if), say it, and "
                "after their yes use save_call_details again, with each place's latitude and "
                "longitude exactly as find_place gave them, and the stops as they are now (an "
                "empty list if there are none)."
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


def _no_number_answer(
    request: SaveDetailsRequest, details: dict[str, Any]
) -> SaveDetailsAnswer | None:
    """The agent's next words when a yes to the price can't be booked for want of a number
    the driver can call, or None when there is one."""
    someone_else = details.get("driver_calls") == "other"
    short = _short_number(request)
    # When the driver calls someone else, only their number matters.
    if short and not (someone_else and short[0] != "contact2_phone"):
        field, count = short
        return _need_number_answer(_too_short(count), field)
    if someone_else:
        if details.get("contact2_phone_last4"):
            return None
        ask = (
            "There's no number for the person the driver should call. Ask: \"And what's the "
            'best number to reach them?"'
        )
        return _need_number_answer(ask, "contact2_phone")
    if has_number(details):
        return None
    # A phone call's own number would have filled the gap, so this call has none.
    ask = (
        "This call has no number of its own, so never ask whether the number they're calling "
        'from is the best one. Ask: "What\'s the best number to reach you?"'
    )
    return _need_number_answer(ask, "contact_phone")


def _too_short(digits: int) -> str:
    said = "1 digit" if digits == 1 else f"{digits} digits"
    return (
        f"The number they gave has only {said}, so it wasn't saved: a whole number has 10, "
        'area code included. Ask: "Could I get the whole number again, with the area code?"'
    )


def _need_number_answer(ask: str, field: str) -> SaveDetailsAnswer:
    """Not booked yet: `ask` gets the number, and `field` is where it goes."""
    return SaveDetailsAnswer(
        ok=False,
        saved=True,
        status=QUOTE,
        need="phone",
        message_for_agent=(
            "Not booked yet: it needs a whole phone number for the driver to call, so never "
            f"tell them it's booked or that they're all set yet. {ask} Then use "
            'save_call_details again with caller_intent "book" and the whole number, area '
            f"code included, in {field}. If they'd rather not give a number, say: \"No "
            'problem. This is a demo line, so a made-up number works too." If they still '
            "won't, say: \"Okay. The driver needs a number to call, so I can't book it "
            f'without one." and then inside end_call: "{TAKE_CARE}"'
        ),
    )


def _another_job_answer() -> SaveDetailsAnswer:
    return SaveDetailsAnswer(
        ok=False,
        saved=False,
        status=BOOKED,
        need="job2",
        message_for_agent=(
            "Nothing was saved: this is a different job from the one already booked, which "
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

"""The live board: the job cards a visitor sees on the demo page during and after a call.

The page asks for the board every 2 seconds. It only ever holds this visitor's own calls
from the last day (their ticket picks them), newest first, with the jobs the agent saved
in each one. A card holds plain facts, never everything the agent saved:

- What was priced comes from get_quote's own copy of the trip: the service, the places
  and the vehicle get_quote was asked to price (each place's map point had to come from
  find_place) and the price it worked out. Only the color comes from what the agent saved,
  when it saved a real one, because it doesn't change the price and a caller may correct
  it after the price. The agent's saves are merged, so a blank never erases a color.
  A job with no price (a person calls back) shows what the agent saved instead.
- How the price was worked out: the trip's miles and each line of the price, saved by
  get_quote with the price, shown only when the lines add up to the job's price.
- Where its map is: the address of a picture this server draws of the same trip (maps.py).
- What the caller pays: the price minus the discount, or nothing when their insurance pays.
- Who the customer is: their name and the last 4 digits of their number (the whole number
  is never saved), and what the dispatcher wrote down (what's wrong, neutral, keys, notes).
  A long number inside a note keeps only its last 4 digits too.
- A booked job gets the text message the customer would get (the demo sends no texts).
  A job a person finishes says why, in plain words. A job with no price and no such reason
  (a vehicle BSV Towing doesn't work on, or no price given) says that, and promises no call.

A finished call also gets its review (after_call.py): the score from 1 to 10 with its
reasons, or why it has none, how long the call was and about what it cost.

Money is in whole cents, like everywhere else. Everything on a card came from a caller or
from Google, and a reason can quote someone's own words, so the page must show it all as
plain text, never as HTML.
"""

import json
import logging
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from pydantic import ValidationError

from towdemo.address import FOLDER
from towdemo.database import BoardRow, FinishedReview
from towdemo.jobs import BOOKED, CALLBACK, COMPANY, is_placeholder
from towdemo.maps import JobMap, job_map
from towdemo.models import (
    SCORE_REASONS,
    CallCard,
    CallReview,
    Fact,
    GetQuoteRequest,
    JobCard,
    MapPicture,
    PriceBreakdown,
    ScoreReason,
    TextMessage,
)
from towdemo.numbers import hide_numbers
from towdemo.pricing import METERS_PER_MILE_TIMES_1000, PRICES, TOW_SERVICES, dollars
from towdemo.quotes import (
    ETA,
    ISLANDS,
    VEHICLES_WE_DONT_TOW,
    dropoff_name,
    inside,
    insurance_pays,
    is_crash,
    is_tow,
    say_when,
    service_of,
    too_heavy,
)

logger = logging.getLogger(__name__)

BOARD_HOURS = 24
"""How far back the board goes."""
MOST_CALLS = 10
"""The most calls the board shows (a visitor can start at most a few a day)."""

ISSUE_WORDS = {
    "damaged_tire_or_suspension": "Flat tire or broken suspension",
    "electrical_issues": "Electrical problem",
    "not_starting": "Won't start",
    "car_accident": "Crash",
    "overheating": "Overheating",
    "no_key_for_vehicle": "No key",
    "transmission_issues": "Transmission problem",
    "mechanical_issues": "Mechanical problem",
    "other": "Something else",
}
"""The agent's words for what's wrong, as the card says them."""
ANSWER_WORDS = {"yes": "Yes", "no": "No", "unsure": "Not sure", "not_sure": "Not sure"}
FUEL_WORDS = {"deliver": "Bring gas to the car", "tow_to_station": "Tow it to a gas station"}
SERVICE_WORDS = {
    "Tow": "tow",
    "Accident": "tow",
    "Winch Out": "winch-out",
    "Tire Service": "tire change",
    "Fuel Delivery": "gas delivery",
    "Lock-Out": "lockout service",
    "Jump Start": "jump start",
}
"""How the text message names each service: "your tow is booked"."""
NO_NAME = "A stop on the way"
"""A stop with no name still counts, so the card's stops and the map's numbered pins agree."""
NO_PRICE = "No price was given for this job, and the demo calls nobody back."
"""The dispatcher may have offered a call back (when the map or pricing wasn't answering)."""
NO_SCORE = {
    "silent": "Nobody said anything on this call, so there's nothing to score.",
    "changed": "This call started with settings that aren't the demo's, so it isn't scored.",
}
"""Why a finished call has no score, by how it ended (see after_call.py)."""


def board(rows: list[BoardRow]) -> list[CallCard]:
    """The visitor's calls, newest first, each with its job cards. The rows come newest call
    first, then by job number; a call with no job yet has one row with no job."""
    calls: list[CallCard] = []
    for row in rows:
        if not calls or calls[-1].conversation_id != row.conversation_id:
            calls.append(
                CallCard(
                    conversation_id=row.conversation_id,
                    started_at=_utc(row.started_at),
                    way="phone" if row.way == "phone" else "browser",
                    code=row.code if row.way == "phone" else None,
                    jobs=[],
                    review=None if row.review is None else call_review(row.review),
                )
            )
        if row.job is not None:
            calls[-1].jobs.append(job_card(row))
    return calls


def call_review(review: FinishedReview) -> CallReview:
    """The call's score and reasons, or why it has no score."""
    no_score = None
    if review.score is None:
        no_score = NO_SCORE.get(review.outcome, "This call has no score.")
    return CallReview(
        score=review.score,
        no_score=no_score,
        reasons=_reasons(review.reasons),
        seconds=review.seconds,
        cost_cents=review.cost_cents,
    )


def job_card(row: BoardRow) -> JobCard:
    """One job's card, from get_quote's copy of the trip when there is one."""
    trip = _priced_trip(row.priced_trip)
    saved = _details(row.details)
    discount = row.discount_cents or 0
    price = row.price_cents
    card: dict[str, Any] = {
        "job": row.job or 1,
        "status": row.status or "",
        "service": _text(saved.get("reason")),
        "pickup": _text(saved.get("pickup_address")),
        "dropoff": _text(saved.get("dropoff_address")) or None,
        "vehicle": _vehicle(saved) or None,
        "price_cents": price,
        "discount_cents": discount if price is not None and discount else None,
        "you_pay_cents": None if price is None else max(0, price - discount),
        "customer": _note(saved.get("contact_name")) or None,
        "phone_last4": _last4(saved.get("contact_phone_last4")),
        "change_asked": row.status == BOOKED and saved.get("change_asked") is True,
    }
    if trip is not None:
        pays = insurance_pays(trip)
        card |= {
            "service": service_of(trip),
            "pickup": _text(trip.pickup_address),
            "dropoff": (_text(dropoff_name(trip)) or None) if is_tow(trip) else None,
            "stops": [_text(stop.address) or NO_NAME for stop in trip.stops or []]
            if is_tow(trip)
            else [],
            "vehicle": _vehicle(trip.model_dump(), _text(saved.get("vehicle_color"))) or None,
            "insurance_pays": pays,
        }
        if pays and price is not None:
            # The insurance pays the whole bill, so the caller pays nothing and no discount shows.
            card |= {"you_pay_cents": 0, "discount_cents": None}
    plan = _breakdown(row.breakdown, price)
    if plan is not None:
        card["price_lines"] = plan.lines
        if plan.meters > 0:
            card["trip_miles"] = tenths_of_a_mile(plan.meters)
        if plan.billed_miles > PRICES.included_miles:
            # Only then do the billed miles change the price.
            card["billed_miles"] = plan.billed_miles
    drawn = job_map(trip, plan)
    if drawn is not None:
        card["map"] = MapPicture(url=_map_url(row, drawn), has_route=bool(drawn.line))
    card["noted"] = noted(saved, trip, plan)
    if row.status == BOOKED:
        card["text_message"] = text_message(card, saved, plan)
    elif row.status == CALLBACK:
        # The same order as get_quote: a vehicle we don't work on is turned away before
        # anything else, so it's never handed to a person.
        refused = refused_vehicle(saved)
        card["handoff"] = None if refused else why_a_person(saved)
        if card["handoff"] is None:
            card["no_price"] = refused or NO_PRICE
    return JobCard.model_validate(card)


def find_map(rows: list[BoardRow], conversation_id: str, job: int) -> JobMap | None:
    """The map of one job on this visitor's board. None when the job isn't theirs, or has
    no map."""
    for row in rows:
        if row.conversation_id == conversation_id and row.job == job:
            return job_map(
                _priced_trip(row.priced_trip), _breakdown(row.breakdown, row.price_cents)
            )
    return None


def _map_url(row: BoardRow, drawn: JobMap) -> str:
    """The picture's address. `v` changes with the map: the server doesn't read it, but the
    browser then asks for the new picture."""
    query = {"call": row.conversation_id, "job": row.job or 1, "v": drawn.version}
    return f"{FOLDER}/api/map?{urlencode(query)}"


def tenths_of_a_mile(meters: int) -> float:
    """The driving distance in miles, rounded up to the next tenth, so it never looks
    shorter than the miles it's billed for: 20,925 meters is 13.0023 miles, shown as 13.1."""
    return -(-meters * 10_000 // METERS_PER_MILE_TIMES_1000) / 10


# ---------------------------------------------------------------- what the dispatcher wrote down


def noted(
    saved: dict[str, Any], trip: GetQuoteRequest | None, plan: PriceBreakdown | None
) -> list[Fact]:
    """What the dispatcher wrote down, in the order a dispatcher asks. An answer get_quote
    priced wins over the agent's save; placeholders like "unknown" never show."""
    priced = trip.model_dump() if trip else {}
    facts: list[Fact] = []

    def add(label: str, text: str | None) -> None:
        if text:
            facts.append(Fact(label=label, text=text))

    def answer(name: str, saved_name: str | None = None) -> str | None:
        return _first(_yes_no, priced.get(name), saved.get(saved_name or name))

    service = priced.get("reason") or saved.get("reason")
    issue = priced.get("vehicle_issue") or saved.get("vehicle_issue")
    crash = (trip is not None and is_crash(trip)) or "Accident" in (service, saved.get("reason"))
    crash = crash or issue == "car_accident"
    add("What's wrong", _first(_issue, priced.get("vehicle_issue"), saved.get("vehicle_issue")))
    add("In their words", _first(_note, saved.get("problem"), priced.get("issue_said")))
    if service in TOW_SERVICES:
        add("Goes into neutral", answer("goes_into_neutral", "neutral"))
    add("Drives", answer("drivable"))
    if answer("needs_winching") == "Yes":
        add("Needs pulling out first", "Yes")
    add("Usable spare tire", answer("has_usable_spare"))
    add("Gas", _first(FUEL_WORDS.get, saved.get("fuel_choice")))
    if crash:  # insurance only matters for a crash
        add("Full coverage", answer("full_coverage", "insurance_full_coverage"))
        add("Insurance company", _first(_note, saved.get("insurance_company")))
    add("Where it's parked", _spot(saved))
    if saved.get("private_property") == "yes":
        add("On private property", "Yes")
    if saved.get("unattended") == "yes":
        add("Nobody with the car", "Yes, paid by link first")
    add("Keys", _first(_note, saved.get("key_location")))
    if plan is not None:
        add("When", _when(plan.arrives_at) or f"As soon as possible, about {ETA}")
    if saved.get("driver_calls") in ("other", "both"):
        label = "Driver calls" if saved["driver_calls"] == "other" else "Driver also calls"
        add(label, _who(saved.get("contact2_name"), saved.get("contact2_phone_last4")))
    add("Notes for the driver", _first(_note, saved.get("special_notes")))
    return facts


def _first(words: Callable[[Any], str | None], *values: Any) -> str | None:
    """The words for the first value that has some, like "Yes" for "yes". A value with no
    words (missing, a placeholder like "unknown", or one the card doesn't know) is skipped,
    so the next one gets its turn: get_quote's answer comes first, then the agent's save."""
    for value in values:
        if value is None or is_placeholder(value):
            continue
        found = words(value)
        if found:
            return found
    return None


def _issue(value: Any) -> str | None:
    return ISSUE_WORDS.get(value) if isinstance(value, str) else None


def _yes_no(value: Any) -> str | None:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return ANSWER_WORDS.get(value) if isinstance(value, str) else None


def _note(value: Any) -> str:
    """Free text from the caller, with any long number in it cut to its last 4 digits."""
    return hide_numbers(_text(value))


def _spot(saved: dict[str, Any]) -> str:
    spot = _text(saved.get("vehicle_spot"))
    if spot == "Other":
        return _note(saved.get("vehicle_spot_other")) or spot
    return spot


def _who(name: Any, last4: Any) -> str:
    """Someone's name and the end of their number, like "Sam, phone ending in 2222"."""
    ending = _last4(last4)
    parts = [_note(name), f"phone ending in {ending}" if ending else ""]
    return ", ".join(part for part in parts if part)


def _when(arrives_at: str | None) -> str:
    """When the driver comes for a job wanted later, like "Friday, December 25 at 9 AM"."""
    if not arrives_at:
        return ""
    try:
        return say_when(datetime.fromisoformat(arrives_at))
    except ValueError:
        return ""


# ---------------------------------------------------------------- the text message and the hand-off


def text_message(
    card: dict[str, Any], saved: dict[str, Any], plan: PriceBreakdown | None
) -> TextMessage:
    """The text a booked customer would get, from the card's own facts. It goes to the
    caller's number, or to the other person's when the caller gave none: then it greets
    that person and says the driver calls them."""
    to = card.get("phone_last4")
    name = card.get("customer")
    # The driver calls the customer, or the person they named (driver_calls "other").
    calls = "calls you"
    if not to and _last4(saved.get("contact2_phone_last4")):
        to, name = _last4(saved.get("contact2_phone_last4")), _note(saved.get("contact2_name"))
    elif saved.get("driver_calls") == "other":
        calls = f"calls {_note(saved.get('contact2_name')) or 'the person you named'}"
    lines = [
        f"{COMPANY}: {_hello(name)} your {SERVICE_WORDS.get(card['service'], 'job')} is booked."
    ]
    lines.append(f"Pickup: {card['pickup']}")
    if card.get("dropoff"):
        lines.append(f"Drop-off: {card['dropoff']}")
    if card.get("vehicle"):
        lines.append(f"Vehicle: {card['vehicle']}")
    pay = card.get("you_pay_cents")
    if card.get("insurance_pays"):
        lines.append("We bill your insurance, so there's nothing for you to pay.")
    elif pay is not None:
        off = card.get("discount_cents")
        lines.append(
            f"Total: {dollars(pay)}" + (f", with your {dollars(off)} discount" if off else "")
        )
    when = _when(plan.arrives_at if plan else None)
    if saved.get("unattended") == "yes":
        if when:
            lines.append(f"Pickup time: {when}")
        lines.append(
            "Our team will call you with the payment link. The driver heads out as soon as "
            "it's paid."
        )
    elif when:
        lines.append(f"Your driver arrives {when} and {calls} on the way.")
    else:
        lines.append(f"Your driver will be there in about {ETA} and {calls} on the way.")
    return TextMessage(to_last4=to, text="\n".join(lines))


def _hello(name: str | None) -> str:
    """ "Hi Pat," from "Pat Example" or "Dr. Pat Example" (a title is skipped), or "Hi,"
    when the name doesn't start with a word."""
    words = [word for word in (name or "").split() if not word.endswith(".")]
    return f"Hi {words[0]}," if words and words[0][0].isalpha() else "Hi,"


def why_a_person(saved: dict[str, Any]) -> str | None:
    """Why a person finishes this job instead of the dispatcher, in plain words, or None
    when no person would: the job just has no price."""
    if saved.get("private_property") == "yes":
        return "The car is on private property, so a person sets up the tow."
    places = [(saved.get("pickup_lat"), saved.get("pickup_lng"))]
    places.append((saved.get("dropoff_lat"), saved.get("dropoff_lng")))
    places += [(stop.get("lat"), stop.get("lng")) for stop in _stop_list(saved)]
    if any(_on_island(lat, lng) for lat, lng in places):
        return "Our tow trucks can't drive out to the island."
    if _heavy_truck(saved):
        return "It's a heavier work truck, which needs our heavy-duty tow truck."
    return None


def refused_vehicle(saved: dict[str, Any]) -> str | None:
    """Why a job has no price when it's a vehicle BSV Towing doesn't work on, or None."""
    vehicle = VEHICLES_WE_DONT_TOW.get(_text(saved.get("vehicle_type")).lower())
    return f"{COMPANY} doesn't work on {vehicle}." if vehicle else None


def _stop_list(saved: dict[str, Any]) -> list[dict[str, Any]]:
    stops = saved.get("stops")
    return [stop for stop in stops if isinstance(stop, dict)] if isinstance(stops, list) else []


def _on_island(lat: Any, lng: Any) -> bool:
    numbers = isinstance(lat, int | float) and isinstance(lng, int | float)
    return numbers and inside(float(lat), float(lng), (ISLANDS,))


def _heavy_truck(saved: dict[str, Any]) -> bool:
    """Whether get_quote would pass this vehicle to a person as too heavy."""
    try:
        request = GetQuoteRequest.model_validate(
            {
                "reason": saved.get("reason") or "Tow",
                "pickup_address": "",
                "pickup_lat": None,
                "pickup_lng": None,
                "vehicle_make": saved.get("vehicle_make", ""),
                "vehicle_model": saved.get("vehicle_model", ""),
                "vehicle_type": saved.get("vehicle_type", ""),
            }
        )
    except ValidationError:
        return False
    return too_heavy(request) is not None


# ---------------------------------------------------------------- reading what was saved


def _priced_trip(saved: str | None) -> GetQuoteRequest | None:
    if not saved:
        return None
    try:
        return GetQuoteRequest.model_validate_json(saved)
    except ValidationError:
        logger.warning("A job's priced trip didn't read back")
        return None


def _breakdown(saved: str | None, price: int | None) -> PriceBreakdown | None:
    """How the price was worked out, only when its lines add up to the job's price."""
    if not saved or price is None:
        return None
    try:
        plan = PriceBreakdown.model_validate_json(saved)
    except ValidationError:
        logger.warning("A job's price breakdown didn't read back")
        return None
    if sum(line.cents for line in plan.lines) != price:
        logger.warning("A job's price breakdown doesn't add up to its price")
        return None
    return plan


def _reasons(saved: str) -> list[ScoreReason]:
    try:
        return SCORE_REASONS.validate_json(saved)
    except ValidationError:
        logger.warning("A call's score reasons didn't read back")
        return []


def _details(saved: str | None) -> dict[str, Any]:
    try:
        found = json.loads(saved or "{}")
    except ValueError:
        logger.warning("A job's details didn't read back")
        return {}
    return found if isinstance(found, dict) else {}


def _text(value: Any) -> str:
    return "" if not isinstance(value, str) or is_placeholder(value) else value.strip()


def _last4(value: Any) -> str | None:
    """The last 4 digits of a number, as saved, or None."""
    return value if isinstance(value, str) and re.fullmatch(r"\d{4}", value) else None


def _vehicle(fields: dict[str, Any], color: str = "") -> str:
    """The vehicle in a few words, like "2015 Honda Civic, gray" or "Harley Sportster, red".
    `color`, when given, wins over the color in `fields`. Nothing when it has no name (a
    color alone isn't a vehicle)."""
    color = color or _text(fields.get("vehicle_color"))
    make_model = " ".join(
        part
        for part in (_text(fields.get("vehicle_make")), _text(fields.get("vehicle_model")))
        if part
    )
    if _text(fields.get("vehicle_type")).lower() == "motorcycle":
        # The make and model first, like get_quote: in a crash call, what the caller said
        # often describes the other car.
        what = make_model or _text(fields.get("vehicle_said")) or "motorcycle"
    else:
        what = " ".join(part for part in (_text(fields.get("vehicle_year")), make_model) if part)
    return f"{what}, {color}" if what and color else what


def _utc(saved: str) -> str:
    """The database's "2026-12-07 23:31:00" (always UTC) as "2026-12-07T23:31:00Z"."""
    return saved.replace(" ", "T") + "Z"

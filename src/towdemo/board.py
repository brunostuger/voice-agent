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
- What the caller pays: the price minus the discount, or nothing when their insurance pays.
- Who the customer is: their name and the last 4 digits of their number (the whole number
  is never saved), and what the dispatcher wrote down (what's wrong, neutral, keys, notes).
  A long number inside a note keeps only its last 4 digits too.
- A booked job gets the text message the customer would get (the demo sends no texts).
  A job a person finishes says why, in plain words.

Money is in whole cents, like everywhere else. Everything on a card came from a caller or
from Google, so the page must show it as plain text, never as HTML.
"""

import json
import logging
import re
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from towdemo.database import BoardRow
from towdemo.jobs import BOOKED, CALLBACK, COMPANY, is_placeholder
from towdemo.models import (
    CallCard,
    Fact,
    GetQuoteRequest,
    JobCard,
    PriceBreakdown,
    TextMessage,
)
from towdemo.pricing import METERS_PER_MILE_TIMES_1000, TOW_SERVICES, dollars
from towdemo.quotes import (
    ETA,
    ISLANDS,
    dropoff_name,
    inside,
    insurance_pays,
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
ANSWER_WORDS = {"yes": "Yes", "no": "No", "unsure": "Not sure"}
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
LONG_NUMBER = re.compile(r"[+(]*\d(?:[\s().-]*\d){6,}\)?")
"""7 digits or more in a row (spaces, dashes, dots and brackets between them allowed): a
phone or claim number a caller said inside free text."""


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
                )
            )
        if row.job is not None:
            calls[-1].jobs.append(job_card(row))
    return calls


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
            card["trip_miles"] = round(plan.meters * 1000 / METERS_PER_MILE_TIMES_1000, 1)
            card["billed_miles"] = plan.billed_miles
    card["noted"] = noted(saved, trip, plan)
    if row.status == BOOKED:
        card["text_message"] = text_message(card, saved, plan)
    elif row.status == CALLBACK:
        card["handoff"] = why_a_person(saved)
    return JobCard.model_validate(card)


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

    service = priced.get("reason") or saved.get("reason")
    add(
        "What's wrong",
        ISSUE_WORDS.get(_first(priced.get("vehicle_issue"), saved.get("vehicle_issue"))),
    )
    add("In their words", _note(_first(saved.get("problem"), priced.get("issue_said"))))
    if service in TOW_SERVICES:
        add(
            "Goes into neutral",
            _yes_no(_first(priced.get("goes_into_neutral"), saved.get("neutral"))),
        )
    add("Drives", _yes_no(_first(priced.get("drivable"), saved.get("drivable"))))
    if _first(priced.get("needs_winching"), saved.get("needs_winching")) is True:
        add("Needs pulling out first", "Yes")
    add(
        "Usable spare tire",
        _yes_no(_first(priced.get("has_usable_spare"), saved.get("has_usable_spare"))),
    )
    add("Gas", FUEL_WORDS.get(_first(saved.get("fuel_choice"))))
    add(
        "Full coverage",
        _yes_no(_first(priced.get("full_coverage"), saved.get("insurance_full_coverage"))),
    )
    add("Insurance company", _note(_first(saved.get("insurance_company"))))
    add("Where it's parked", _spot(saved))
    if saved.get("private_property") == "yes":
        add("On private property", "Yes")
    if saved.get("unattended") == "yes":
        add("Nobody with the car", "Yes, paid by link first")
    add("Keys", _note(_first(saved.get("key_location"))))
    if plan is not None:
        add("When", _when(plan.arrives_at) or f"As soon as possible, about {ETA}")
    if saved.get("driver_calls") in ("other", "both"):
        label = "Driver calls" if saved["driver_calls"] == "other" else "Driver also calls"
        add(label, _who(saved.get("contact2_name"), saved.get("contact2_phone_last4")))
    add("Notes for the driver", _note(_first(saved.get("special_notes"))))
    return facts


def _first(*values: Any) -> Any:
    """The first real answer: not missing, not blank and not a placeholder. False counts."""
    for value in values:
        if value is None or value == "" or is_placeholder(value):
            continue
        return value
    return None


def _yes_no(value: Any) -> str | None:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return ANSWER_WORDS.get(value) if isinstance(value, str) else None


def _note(value: Any) -> str:
    """Free text from the caller, with any long number in it cut to its last 4 digits."""
    return hide_numbers(_text(value))


def hide_numbers(text: str) -> str:
    """A phone or claim number inside free text, like "call my wife at 310-555-0222",
    keeps only its last 4 digits: "call my wife at [number ending in 0222]"."""

    def last4(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group())
        return f"[number ending in {digits[-4:]}]"

    return LONG_NUMBER.sub(last4, text)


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
    """The text a booked customer would get, from the card's own facts."""
    name = (card.get("customer") or "").split()
    hello = f"Hi {name[0]}," if name else "Hi,"
    lines = [f"{COMPANY}: {hello} your {SERVICE_WORDS.get(card['service'], 'job')} is booked."]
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
    # The driver calls the customer, or the person they named (driver_calls "other").
    calls = "calls you"
    if saved.get("driver_calls") == "other":
        calls = f"calls {_note(saved.get('contact2_name')) or 'the person you named'}"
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
    to = card.get("phone_last4") or _last4(saved.get("contact2_phone_last4"))
    return TextMessage(to_last4=to, text="\n".join(lines))


def why_a_person(saved: dict[str, Any]) -> str:
    """Why a person finishes this job instead of the dispatcher, in plain words."""
    if saved.get("private_property") == "yes":
        return "The car is on private property, so a person sets up the tow."
    places = [(saved.get("pickup_lat"), saved.get("pickup_lng"))]
    places.append((saved.get("dropoff_lat"), saved.get("dropoff_lng")))
    places += [(stop.get("lat"), stop.get("lng")) for stop in _stop_list(saved)]
    if any(_on_island(lat, lng) for lat, lng in places):
        return "Our tow trucks can't drive out to the island."
    if _heavy_truck(saved):
        return "It's a heavier work truck, which needs our heavy-duty tow truck."
    return "No price was given for this job in the call."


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

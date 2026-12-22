"""get_quote and apply_discount: the dispatcher's two price tools.

get_quote, in order:
1. Turn away what BSV Towing doesn't do (RVs, trailers, off-road vehicles), pass
   heavy work trucks and island jobs to a person, and make a tire change with no good
   spare a tow (we carry no spare tires).
2. If something the price needs is missing, tell the dispatcher the one next thing to
   ask, with no price. The questions come in the order a dispatcher asks them.
   Every place must be one find_place gave the agent in this very call (the pickup
   one in Los Angeles County), or it gets looked up first.
3. Measure the drive with Google Routes, through any stops, with a deadline, counted
   against the call's and the day's Google budget (budget.py).
4. Price it (pricing.py), remember it for apply_discount and the job card (with how it
   was worked out, line by line), and write the dispatcher's price line in
   `message_for_agent`.

apply_discount takes the one-time discount off the last price get_quote gave in
this call. It never trusts a number from the agent: it reads the price it saved.

Prices and the discount take a few seconds on purpose. A price that comes back
instantly sounds made up on the phone, and the discount "hold" is part of the sales
step. A question comes back as soon as the agent's short "one second" line is done.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise

from towdemo.budget import LOS_ANGELES, CallBudget
from towdemo.database import Database, FoundSpot
from towdemo.google import (
    BudgetSpentError,
    GoogleMaps,
    GoogleRefusedError,
    HttpError,
    Point,
    Route,
)
from towdemo.models import (
    NOT_SAID,
    ApplyDiscountAnswer,
    ApplyDiscountRequest,
    GetQuoteAnswer,
    GetQuoteRequest,
    Insurance,
    PriceBreakdown,
    PriceLine,
    Stop,
)
from towdemo.numbers import hide_in_fields
from towdemo.pricing import (
    PRICES,
    TOW_SERVICES,
    Cents,
    Job,
    Quote,
    Service,
    VehicleSize,
    discount,
    dollars,
    price,
)
from towdemo.spoken import distance_words, miles_between, plain_words

logger = logging.getLogger(__name__)

ETA = "30 to 45 minutes"
"""How soon a driver gets there. Must match the agent's {{eta}} value."""

YARD = Point(34.0013, -118.2148)
"""BSV Towing's made-up yard, in the industrial area south of downtown LA."""
YARD_NAME = "our yard in Vernon"

FUEL_GALLONS = 2

# Rough boxes around Los Angeles County and California. save_call_details keeps only map
# points inside them (get_quote checks each place against find_place's memory instead).
# The county has two boxes: the mainland, and its islands (Santa Catalina and San Clemente).
type Boxes = tuple[tuple[float, float, float, float], ...]
ISLANDS = (32.75, -118.65, 33.50, -118.25)
"""Santa Catalina and San Clemente: in the county, but a tow from there needs a barge."""
LA_COUNTY_BOXES: Boxes = ((33.70, -118.95, 34.82, -117.64), ISLANDS)
CALIFORNIA_BOXES: Boxes = ((32.53, -124.42, 42.01, -114.13),)

FAVOR = (
    "Let me see what I can do for you on the price. Just a quick favor though: if you "
    "still call around after this discount and another company matches our price, give "
    "us a call back before you go with them. Alright?"
)
CALL_BACK_GOODBYE = "No problem at all. If you need us, just give us a call back. Have a good one."
IN_THEIR_LANGUAGE = " The quoted lines are English examples: say them in the caller's language."

DEMO_ONLY_NEW_JOBS = (
    "Say: \"This demo line only books new jobs, so I can't change that booking here. "
    "I can get you a price for a new tow, though.\" Don't use get_quote with change_of again."
)


@dataclass(frozen=True)
class Timing:
    price_seconds: float = 5.0
    """A price takes at least this long, so it doesn't sound made up."""
    question_seconds: float = 2.0
    """A "not yet" answer (a question, a refusal, a hand-off to a person) takes at least
    this long, so the agent's short "one second for the quote" line is finished before it
    arrives (find_place waits for the same reason). Any longer, and the caller would hear
    silence before every question."""
    problem_seconds: float = 3.0
    """An answer that something went wrong (no route, pricing down) takes at least this long."""
    route_seconds: float = 8.0
    """The longest the Google Routes lookup may take."""
    tool_seconds: float = 14.0
    """The longest a price may take in all, database included: ElevenLabs waits 20 seconds."""
    database_seconds: float = 4.0
    """The longest apply_discount waits for the database before asking to try again."""
    discount_seconds: float = 15.0
    """The discount hold: the caller hears silence, then good news."""
    no_discount_seconds: float = 5.0


# ---------------------------------------------------------------- get_quote


async def get_quote(
    request: GetQuoteRequest,
    google: GoogleMaps,
    database: Database,
    timing: Timing | None = None,
    now: datetime | None = None,
) -> GetQuoteAnswer:
    timing = timing or Timing()
    started = time.monotonic()
    try:
        async with asyncio.timeout(timing.tool_seconds):
            answer, wait = await _quote(request, google, database, timing, now)
    except Exception:
        # A database or lookup failure must still give the dispatcher her next words.
        logger.exception("get_quote failed")
        answer, wait = _down_answer(), timing.problem_seconds
    logger.info(
        "get_quote reason=%s ok=%s need=%s price=%s ms=%d",
        request.reason,
        answer.ok,
        answer.need,
        answer.price,
        (time.monotonic() - started) * 1000,
    )
    await _wait_until(started + wait)
    if any(mark in answer.message_for_agent for mark in ('"', "“")):
        answer.message_for_agent += IN_THEIR_LANGUAGE
    return answer


async def _quote(
    request: GetQuoteRequest,
    google: GoogleMaps,
    database: Database,
    timing: Timing,
    now: datetime | None,
) -> tuple[GetQuoteAnswer, float]:
    """The answer, and the least number of seconds it should take."""
    if request.change_of.strip():
        return GetQuoteAnswer(ok=False, need="change", message_for_agent=DEMO_ONLY_NEW_JOBS), 0

    job_number = request.job or 1
    if request.what_if and request.conversation_id:
        saved = await database.last_quote(request.conversation_id, job_number)
        if saved:
            request = _fill_from(saved.details, request)

    blocked = (
        refuse(request)
        or too_heavy(request)
        or on_an_island(request)
        or no_spare(request)
        or missing_answer(request)
        or vehicle_size_question(request)
    )
    if blocked:
        return blocked, timing.question_seconds

    if not request.conversation_id:
        # The agent's tool settings always fill in the call's id. Without it, nothing
        # shows which places find_place gave this call, and there's no budget to count.
        logger.error("get_quote got no conversation_id; check the tool's settings")
        return _down_answer(), timing.problem_seconds
    not_looked_up = bad_places(request, await database.found_places(request.conversation_id))
    if not_looked_up:
        return not_looked_up, timing.question_seconds

    points = route_points(request)
    budget = CallBudget(database, request.conversation_id)
    try:
        async with asyncio.timeout(timing.route_seconds):
            if is_tow(request):
                route = await google.for_call(budget).driving_route(points)
            else:
                route = Route(meters=0, line=())
    except TimeoutError:
        logger.warning("get_quote: Google Routes was too slow")
        return _slow_answer(), 0
    except BudgetSpentError as error:
        logger.warning("get_quote: %s", error)
        return _limit_answer(error.whole_day), timing.problem_seconds
    except (GoogleRefusedError, HttpError) as error:
        logger.warning("get_quote: Google Routes refused or failed: %s", error)
        return _down_answer(), timing.problem_seconds
    except Exception:
        logger.exception("get_quote: the Google Routes lookup failed")
        return _down_answer(), timing.problem_seconds
    if route is None:
        return _no_route_answer(), timing.problem_seconds

    when = scheduled_time(request.scheduled_at, now)
    job = Job(
        service=service_of(request),
        meters=route.meters,
        size=vehicle_size(request),
        accident=is_crash(request),
        winching=bool(request.needs_winching),
        no_neutral=request.goes_into_neutral == "no" and needs_neutral(request),
        loaded=bool(request.is_loaded),
        after_hours=after_hours(when or _now(now)),
        storage_days=_storage_days(request),
    )
    quote = price(job)
    if request.what_if:
        discounted = await database.discount_given(request.conversation_id)
        off = discount(quote.total) if discounted else None
        return _what_if_answer(request, quote.total, off), timing.price_seconds

    off = await database.save_quote(
        request.conversation_id,
        job_number,
        _details(request),
        quote.total,
        discount(quote.total),
        breakdown(quote, route, when).model_dump_json(),
    )
    return _price_answer(request, quote.total, quote.miles, off, when), timing.price_seconds


# ---------------------------------------------------------------- what's missing


VEHICLES_WE_DONT_TOW = {
    "rv": "an RV or motorhome",
    "trailer": "a trailer",
    "container": "a container",
    "offroad": "an off-road vehicle",
}


def refuse(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """BSV Towing tows cars, SUVs, pickups, vans and motorcycles, nothing bigger."""
    kind = request.vehicle_type.strip().lower()
    if kind in VEHICLES_WE_DONT_TOW:
        return GetQuoteAnswer(
            ok=False,
            decline=True,
            message_for_agent=(
                "Don't give a price. Say once, plainly: \"I'm sorry, we only work on cars, "
                f"SUVs, pickups, vans and motorcycles, so we can't help with "
                f"{VEHICLES_WE_DONT_TOW[kind]}.\" Then ask if there's anything else you "
                "can help with."
            ),
        )
    return None


@dataclass(frozen=True)
class Question:
    need: str
    words: str
    fields: str = ""
    """Where the answer goes, by field name, so the agent fills the field get_quote reads."""
    dont_know: str = ""
    """What to send when the caller doesn't know, so get_quote never asks it again."""
    hint: str = ""
    lookup: str = ""
    """For a place ("pickup" or "dropoff"): it goes through find_place, never straight here."""
    after: str = (
        "After their answer, go on with anything else your steps still need, then use "
        "get_quote again."
    )
    """What to do after the caller answers. Not "come straight back": every get_quote
    call makes the agent say a "one second for the quote" line first."""


def missing(request: GetQuoteRequest) -> list[Question]:
    """Everything get_quote still needs, in the order a dispatcher asks for it."""
    questions: list[Question] = []
    if not (request.pickup_lat and request.pickup_lng):
        if not _placeholder(request.pickup_address):
            questions.append(Question("pickup", "", lookup="pickup"))
        else:
            questions.append(Question("pickup", "Where's the car right now?", lookup="pickup"))
    crash = is_crash(request)
    if (
        crash
        and request.full_coverage is None
        and not request.crash_long_ago
        and not request.what_if
    ):
        questions.append(
            Question(
                "insurance",
                "Do you have full coverage insurance?",
                fields="full_coverage",
                dont_know="false",
            )
        )
    if is_tow(request) and not _goes_to_yard(request) and not request.what_if:
        if _placeholder(request.dropoff_address):
            questions.append(Question("dropoff", "And where are we taking it?", lookup="dropoff"))
        elif not (request.dropoff_lat and request.dropoff_lng):
            questions.append(Question("dropoff", "", lookup="dropoff"))
    kind = request.vehicle_type.strip().lower()
    if kind == "motorcycle":
        if not (request.vehicle_said or request.vehicle_make or request.vehicle_model):
            questions.append(
                Question(
                    "vehicle",
                    "What kind of motorcycle is it?",
                    fields="vehicle_said",
                    dont_know="unknown",
                )
            )
    elif not request.vehicle_make.strip() and not request.vehicle_model.strip():
        questions.append(
            Question(
                "vehicle",
                "What's the year, make and model of the vehicle?",
                fields="vehicle_year, vehicle_make and vehicle_model",
                dont_know="unknown",
            )
        )
    elif not request.vehicle_model.strip():
        questions.append(
            Question(
                "vehicle",
                f"And what model is the {_make_said(request)}?",
                fields="vehicle_model",
                dont_know="unknown",
            )
        )
    elif not request.vehicle_year.strip() and not (
        _placeholder(request.vehicle_make) and _placeholder(request.vehicle_model)
    ):
        # A caller who doesn't know the car won't know its year either.
        questions.append(
            Question(
                "year",
                "Do you know what year it is?",
                fields="vehicle_year",
                dont_know="unknown",
                hint="a rough year is fine; unknown only once they couldn't give a rough one",
            )
        )
    if not request.vehicle_color.strip() and not request.what_if:
        questions.append(
            Question("color", "And what color is it?", fields="vehicle_color", dont_know="unknown")
        )
    issue_known = request.vehicle_issue.strip() or request.issue_said.strip()
    if request.reason == "Tow" and not crash and request.drivable != "yes" and not issue_known:
        questions.append(
            Question(
                "issue",
                "Can you tell me what's wrong with the vehicle?",
                fields="vehicle_issue, with their own words in issue_said",
                dont_know="unknown",
            )
        )
    if needs_neutral(request) and not request.goes_into_neutral and not request.what_if:
        questions.append(
            Question(
                "neutral",
                "Does it go into neutral, do you know?",
                fields="goes_into_neutral",
                dont_know="not_sure",
            )
        )
    if request.reason == "Tire Service" and request.has_usable_spare is None:
        questions.append(
            Question(
                "spare",
                "Do you have a spare tire in good shape?",
                fields="has_usable_spare",
                dont_know="false",
            )
        )
    return questions


def missing_answer(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """Only the first missing thing, never the whole list.

    The agent asks its own questions and uses get_quote once it has everything; this
    answer is the safety net for when it comes too early. Given a list here, it worked
    down the list and asked again for things the caller had already said. With one
    thing at a time, the next answer is worked out from what it filled in, so anything
    already said is skipped in code.
    """
    questions = missing(request)
    if not questions:
        return None
    return GetQuoteAnswer(
        ok=False,
        need=questions[0].need,
        message_for_agent="Don't give a price yet and don't mention it. " + ask_one(questions[0]),
    )


def ask_one(question: Question) -> str:
    """The agent's words for one missing thing.

    It names the field the answer goes in, and what to send for "I don't know": without
    those, get_quote would ask the same thing again and the agent would come straight
    back, over and over. A place goes to find_place first, never straight to get_quote.
    Field values are written without quote marks, so they aren't taken as words to say
    in the caller's language."""
    if question.lookup:
        near = (
            ", with near_lat and near_lng from the pickup" if question.lookup == "dropoff" else ""
        )
        place = "pickup" if question.lookup == "pickup" else "drop-off"
        look = f"look up the {place} with find_place (role {question.lookup}{near}) and confirm it"
        if not question.words:
            return f"First {look}, then use get_quote again."
        return (
            f'Still missing: "{question.words}" If the caller already told you, never ask it '
            f"again; if not, ask only that. Then {look}, and use get_quote again."
        )
    hint = f" ({question.hint})" if question.hint else ""
    dont_know = (
        f", or {question.dont_know} if they said they don't know" if question.dont_know else ""
    )
    return (
        f'Still missing: "{question.words}"{hint}. Their answer goes in {question.fields}'
        f"{dont_know}. If the caller already told you, never ask it again: use get_quote again "
        f"right away with it filled in. If not, ask only that. {question.after}"
    )


def no_spare(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """BSV Towing carries no spare tires: without a good spare, a tire change is a tow."""
    if request.reason != "Tire Service" or request.has_usable_spare is not False:
        return None
    return GetQuoteAnswer(
        ok=False,
        need="tow",
        message_for_agent=(
            "Don't give a price: we don't carry spare tires, so without a good spare it's a "
            "tow. Offer it and, unless they already said where it's going, ask, like \"No "
            "worries, we can tow it to get it fixed. Do you have a place in mind, or want me to "
            "find the closest tire shop that's open?\" Once the pickup is confirmed, look up "
            "their place with find_place "
            "(role dropoff, with near_lat and near_lng from the pickup; nearest true for the "
            "closest tire shop), confirm it, then use get_quote again with reason Tow and "
            "vehicle_issue damaged_tire_or_suspension."
        ),
    )


def vehicle_size_question(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """Pickups come in two sizes. A regular one costs a little more than a car; a
    heavier work truck needs a bigger tow truck, so a person takes it from there."""
    if not is_tow(request) or not is_pickup(request):
        return None
    # One question per turn, but one get_quote round: the size, then the load on the
    # agent's next turn. A light truck (1) counts as a regular pickup; 3 and up go to a person.
    if request.weight_class is None or request.weight_class < 1:
        size = Question(
            "weight_class",
            "Is it a regular pickup, or a heavier work truck?",
            fields="weight_class (2 for a regular pickup, 3 for a heavier work truck)",
            dont_know="2",
            after=(
                "After their answer, if it's a regular pickup, ask \"Is it carrying a load "
                'right now, like cargo or equipment?" on your next turn, unless they already '
                "said; then use get_quote again with weight_class and is_loaded."
            ),
        )
        return GetQuoteAnswer(
            ok=False,
            need="weight_class",
            vehicle_question=True,
            message_for_agent="Don't give a price yet. " + ask_one(size),
        )
    if request.weight_class >= 3:
        return _heavy_truck_answer()
    if request.is_loaded is None:
        load = Question(
            "loaded",
            "Is it carrying a load right now, like cargo or equipment?",
            fields="is_loaded (true or false)",
            dont_know="false",
        )
        return GetQuoteAnswer(
            ok=False,
            need="loaded",
            vehicle_question=True,
            message_for_agent="Don't give a price yet. " + ask_one(load),
        )
    return None


def too_heavy(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """A truck too heavy for our tow trucks goes to a person, before any other question.
    That counts for pulling one out (Winch Out) too. The words catch the usual ones, and
    weight class 3 any truck the agent was told is a heavier one."""
    if request.vehicle_type.strip().lower() == "motorcycle":
        return None  # a BMW F 650 is a motorcycle, a Ford F-650 a heavy truck
    if request.reason == "Accident":
        # The caller's words about a crash often name the other car ("a food truck hit me").
        request = request.model_copy(update={"vehicle_said": ""})
    words = _vehicle_words(request)
    for name, not_heavy in LOOKALIKES:
        if words & name:
            words = words - not_heavy
    heavy = bool(words & HEAVY_WORDS) or (request.weight_class or 0) >= 3
    if request.reason in (*TOW_SERVICES, "Winch Out") and heavy:
        return _heavy_truck_answer()
    return None


def on_an_island(request: GetQuoteRequest) -> GetQuoteAnswer | None:
    """Catalina and San Clemente are in the county, but our trucks can't drive there."""
    places = [(request.pickup_lat, request.pickup_lng)]
    if is_tow(request) and not _goes_to_yard(request):
        places.append((request.dropoff_lat, request.dropoff_lng))
    places += [(stop.lat, stop.lng) for stop in _stops(request)]
    if any(lat and lng and inside(lat, lng, (ISLANDS,)) for lat, lng in places):
        return _island_answer()
    return None


def _heavy_truck_answer() -> GetQuoteAnswer:
    return GetQuoteAnswer(
        ok=False,
        transfer=True,
        weight_class=3,
        message_for_agent=(
            "Don't give a price. Say: \"For a heavier work truck we send a bigger tow "
            "truck, so I'll have our heavy-duty dispatcher call you right back with the "
            'price." Then take their name and number to pass it on.'
        ),
    )


SAME_SPOT_MILES = 0.06
"""How close (about 100 meters) a place must be to one find_place gave, to be that place.
The agent copies find_place's numbers digit for digit; this only forgives rounding."""


def bad_places(request: GetQuoteRequest, found: list[FoundSpot]) -> GetQuoteAnswer | None:
    """Every place must be one find_place gave the agent in this call (`found`), and the
    pickup must be in Los Angeles County. Anything else gets looked up first."""
    checks = [("pickup", request.pickup_lat, request.pickup_lng, True)]
    if is_tow(request) and not _goes_to_yard(request):
        checks.append(("dropoff", request.dropoff_lat, request.dropoff_lng, False))
    checks += [("stop", stop.lat, stop.lng, False) for stop in _stops(request)]
    for role, lat, lng, needs_area in checks:
        if lat is None or lng is None or not was_found(lat, lng, found, needs_area):
            return GetQuoteAnswer(
                ok=False,
                need=role,
                message_for_agent=(
                    f"Don't give a price. That {role} didn't come from find_place. Look it "
                    "up with find_place, confirm it with the caller, then use get_quote again "
                    "with exactly the latitude and longitude it gives."
                ),
            )
    return None


def was_found(lat: float, lng: float, found: list[FoundSpot], needs_area: bool) -> bool:
    """Whether find_place gave this place in this call (in the pickup area, if it must be)."""
    here = Point(lat, lng)
    return any(
        miles_between(here, Point(spot.lat, spot.lng)) <= SAME_SPOT_MILES
        and (spot.in_area or not needs_area)
        for spot in found
    )


# ---------------------------------------------------------------- the vehicle


PICKUP_WORDS = {
    "f150", "f250", "f350", "silverado", "sierra", "ram", "tundra", "tacoma", "titan",
    "frontier", "colorado", "canyon", "ranger", "ridgeline", "gladiator", "maverick",
    "cybertruck", "pickup",
}  # fmt: skip
VAN_WORDS = {
    "transit", "sprinter", "promaster", "express", "savana", "econoline", "nv200", "nv2500",
    "nv3500", "metris", "van", "bus",
}  # fmt: skip
"""Vans, and a VW bus (any other bus goes to a person, see HEAVY_WORDS)."""
ELECTRIC_MAKES = {"tesla", "rivian", "lucid", "polestar"}
HEAVY_WORDS = {
    "f450", "f550", "f650", "f750", "npr", "nqr", "nrr", "hino", "freightliner", "kenworth",
    "peterbilt", "mack", "semi", "semitruck", "18wheeler", "bigrig", "tractor", "boxtruck", "e450",
    "bus", "schoolbus", "shuttlebus", "uhaul", "movingtruck", "dumptruck", "ram4500", "ram5500",
    "4500", "5500", "6500", "4500hd", "5500hd", "6500hd", "garbagetruck", "cementtruck",
    "foodtruck", "deliverytruck", "firetruck", "international", "navistar", "fuso",
}  # fmt: skip
"""Trucks too heavy for our tow trucks: a person takes these, like a heavier work truck."""
LOOKALIKES = (
    ({"vw", "volkswagen"}, {"bus"}),
    ({"mercedes", "mercedesbenz", "benz"}, {"e450"}),
    ({"scout", "travelall"}, {"international"}),
)
"""Ordinary cars that share a word with a heavy truck: a VW bus is a van, a Mercedes E450 a
sedan (Ford's E-450 is a truck), and an International Scout an old SUV."""


def _vehicle_words(request: GetQuoteRequest) -> set[str]:
    """The words said about the vehicle, plus each pair joined, so "F 450" and
    "box truck" match "f450" and "boxtruck".

    What the caller said in their own words counts only when there's no make or model:
    in a crash call it often describes the other car ("a bus rear-ended it")."""
    own_words = (
        "" if (request.vehicle_make or request.vehicle_model).strip() else request.vehicle_said
    )
    said = f"{request.vehicle_make} {request.vehicle_model} {own_words} {request.vehicle_type}"
    words = re.sub(r"[^a-z0-9 ]", "", said.lower().replace("-", "")).split()
    return set(words) | {first + second for first, second in pairwise(words)}


def is_pickup(request: GetQuoteRequest) -> bool:
    words = _vehicle_words(request)
    if words & VAN_WORDS:
        return False  # A Ram ProMaster is a van, though Ram also makes pickups.
    # "Santa Cruz" is Hyundai's pickup; "Cruz" alone is a Chevy car.
    return bool(words & PICKUP_WORDS) or {"santa", "cruz"} <= words


def vehicle_size(request: GetQuoteRequest) -> VehicleSize:
    if request.vehicle_type.strip().lower() == "motorcycle":
        return "motorcycle"
    if is_pickup(request) or _vehicle_words(request) & VAN_WORDS:
        return "pickup_or_van"
    return "car"


def is_crash(request: GetQuoteRequest) -> bool:
    return request.reason == "Accident" or (request.reason == "Tow" and bool(request.accident))


NO_NEUTRAL_NEEDED = {"damaged_tire_or_suspension", "no_key_for_vehicle", "car_accident"}


def needs_neutral(request: GetQuoteRequest) -> bool:
    """Only a tow of a car that doesn't drive, unless neutral can't matter: a tire
    problem, no key, a crash, a motorcycle or an electric car."""
    return (
        request.reason == "Tow"
        and not is_crash(request)
        and request.drivable != "yes"
        and request.vehicle_issue not in NO_NEUTRAL_NEEDED
        and request.vehicle_type.strip().lower() != "motorcycle"
        and not (_vehicle_words(request) & ELECTRIC_MAKES)
    )


# ---------------------------------------------------------------- time


def scheduled_time(scheduled_at: str, now: datetime | None) -> datetime | None:
    """A tow wanted later, like "2026-10-30T09:00", read as Los Angeles time.

    Only a time from now to 60 days ahead counts; anything else is treated as "now".
    """
    if not scheduled_at.strip():
        return None
    try:
        when = datetime.fromisoformat(scheduled_at.strip())
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=LOS_ANGELES)
    current = _now(now)
    if current <= when <= current + timedelta(days=60):
        return when.astimezone(LOS_ANGELES)
    return None


def after_hours(moment: datetime) -> bool:
    """Nights from 8 pm to 6 am, and all of Saturday and Sunday, Los Angeles time."""
    local = moment.astimezone(LOS_ANGELES)
    return local.weekday() >= 5 or local.hour >= 20 or local.hour < 6


def say_when(moment: datetime) -> str:
    """'Friday, October 30 at 9 AM' or 'at 9:30 AM'."""
    local = moment.astimezone(LOS_ANGELES)
    hour = local.hour % 12 or 12
    minutes = f":{local.minute:02d}" if local.minute else ""
    half = "AM" if local.hour < 12 else "PM"
    return f"{local:%A}, {local:%B} {local.day} at {hour}{minutes} {half}"


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(LOS_ANGELES)


# ---------------------------------------------------------------- the answers


def _price_answer(
    request: GetQuoteRequest,
    total: Cents,
    miles: int,
    off: Cents | None,
    when: datetime | None,
) -> GetQuoteAnswer:
    said_price = dollars(total)
    stops = _stops(request)
    extras = ""
    if stops:
        extras += (
            ", and that covers the stop"
            if len(stops) == 1
            else (f", and that covers all {len(stops)} stops")
        )
        extras += " on the way"
    days = _storage_days(request)
    if days:
        extras += (
            f", and that includes {days} {'day' if days == 1 else 'days'} of storage at "
            f"our yard, at {dollars(PRICES.storage_per_day)} a day"
        )
    if request.reason == "Fuel Delivery":
        extras += f", and that includes {FUEL_GALLONS} gallons of gas"
    arrival = (
        f"We'll have a driver there {say_when(when)}."
        if when
        else f"I can have a driver there in about {ETA}."
    )

    answer = GetQuoteAnswer(
        ok=True,
        message_for_agent="",
        price=whole_dollars(total),
        price_text=said_price,
        price_cents=total,
        trip_distance=distance_words(miles) if miles else None,
        weight_class=request.weight_class,
        pickup_address=request.pickup_address,
        dropoff_address=dropoff_name(request) if is_tow(request) else None,
        stops=[stop.address for stop in stops] or None,
        fuel_gallons=FUEL_GALLONS if request.reason == "Fuel Delivery" else None,
    )

    if insurance_pays(request):
        answer.insurance = Insurance(customer_pays=0, bill_insurance=whole_dollars(total))
        answer.message_for_agent = (
            "Don't say a price: their insurance pays. Say: \"Good news, with full coverage "
            "we take it to our yard and bill your insurance directly, so there's nothing for "
            f'you to pay today. {arrival}" and straight on: "Would you like me to get a '
            'driver out there?" If they want it taken somewhere else instead, use get_quote '
            "again with own_dropoff_anyway true and their place as the drop-off."
        )
        return answer

    if off is not None:
        answer.new_price = whole_dollars(total - off)
        line = (
            f"So with that it comes out to {said_price}, and with the same discount, "
            f"{dollars(total - off)}{extras}. {arrival}"
        )
    else:
        line = f"So it's going to be {said_price}{extras}. {arrival}"
    own_place = ""
    if request.own_dropoff_anyway and is_crash(request):
        own_place = (
            " If they ask about insurance: they pay us, and their insurance can pay them "
            "back with our receipt."
        )
    answer.message_for_agent = (
        f'Say: "{line}" and straight on: "Would you like me to get this going for you?" '
        "If they push back on the price, ask your favor first (the discount step). If they "
        f'say no or want to think about it, say inside end_call: "{CALL_BACK_GOODBYE}"' + own_place
    )
    return answer


def _what_if_answer(request: GetQuoteRequest, total: Cents, off: Cents | None) -> GetQuoteAnswer:
    if off is not None:
        line = f"So that one would be {dollars(total)}, and with the same discount, " + dollars(
            total - off
        )
    else:
        line = f"So that one would be {dollars(total)}"
    return GetQuoteAnswer(
        ok=True,
        what_if=True,
        price=whole_dollars(total),
        price_text=dollars(total),
        price_cents=total,
        new_price=whole_dollars(total - off) if off is not None else None,
        message_for_agent=(
            f'Say: "{line}. Which one are we going with?" Nothing about their job changed. '
            "If they switch, use get_quote again with the new details and without what_if."
        ),
    )


def _slow_answer() -> GetQuoteAnswer:
    return GetQuoteAnswer(
        ok=False,
        slow=True,
        message_for_agent=(
            'Say: "Almost there, one more second." and use get_quote again with the same '
            "details. If it's slow a second time, offer to have a dispatcher call them back "
            "with the price."
        ),
    )


def _down_answer() -> GetQuoteAnswer:
    return GetQuoteAnswer(
        ok=False,
        lookup_down=True,
        message_for_agent=(
            "Don't give a price. Say: \"I'm sorry, our pricing system isn't answering right "
            'now. Can I have a dispatcher call you right back with the price?"'
        ),
    )


def _limit_answer(whole_day: bool) -> GetQuoteAnswer:
    """The Google budget for routes is spent: for this call, or for the whole demo today."""
    if whole_day:
        line = (
            "Sorry, the demo line has used up today's price lookups, so I can't work out a "
            "price right now. Please try again tomorrow."
        )
    else:
        line = (
            "Sorry, this demo call can't work out any more prices. You're welcome to start "
            "a new demo call."
        )
    return GetQuoteAnswer(
        ok=False,
        limit_reached="day" if whole_day else "call",
        message_for_agent=(
            "Don't give a new price, and don't use get_quote again in this call: the demo's "
            "price lookups are used up. If the caller wants a price you already gave earlier "
            "in this call, you can still book that one as usual. Otherwise say: "
            f'"{line}" Then say goodbye inside end_call.'
        ),
    )


def _island_answer() -> GetQuoteAnswer:
    return GetQuoteAnswer(
        ok=False,
        transfer=True,
        message_for_agent=(
            "Don't give a price. Say: \"Our trucks can't drive out to the island, so I'll have "
            'a dispatcher call you right back about it." Then take their name and number to '
            "pass it on."
        ),
    )


def _no_route_answer() -> GetQuoteAnswer:
    return GetQuoteAnswer(
        ok=False,
        need="route",
        message_for_agent=(
            "Don't give a price. I couldn't measure the drive between those places. Confirm "
            "both addresses with the caller and look up whichever one is wrong with find_place."
        ),
    )


# ---------------------------------------------------------------- small helpers


def breakdown(quote: Quote, route: Route, when: datetime | None) -> PriceBreakdown:
    """How a price was worked out, to save with it: the job card shows it later, and it
    can't be worked out again then (Google's miles and the night extra can change)."""
    return PriceBreakdown(
        meters=route.meters,
        billed_miles=quote.miles,
        lines=[PriceLine(label=line.label, cents=line.cents) for line in quote.lines],
        arrives_at=when.isoformat() if when else None,
        route=[(point.lat, point.lng) for point in route.line],
    )


def whole_dollars(cents: Cents) -> int:
    """The agent's answer fields are whole dollars, as its tool settings expect. Every price here
    is whole dollars (the random-trip tests check it), so nothing is ever rounded away."""
    dollars_part, rest = divmod(cents, 100)
    if rest:
        raise ValueError(f"{cents} cents is not a whole number of dollars")
    return dollars_part


def is_tow(request: GetQuoteRequest) -> bool:
    return request.reason in TOW_SERVICES


def service_of(request: GetQuoteRequest) -> Service:
    return "Accident" if is_crash(request) else request.reason


def insurance_pays(request: GetQuoteRequest) -> bool:
    return (
        is_crash(request)
        and bool(request.full_coverage)
        and not request.crash_long_ago
        and not request.own_dropoff_anyway
    )


def _goes_to_yard(request: GetQuoteRequest) -> bool:
    return bool(request.dropoff_is_our_yard) or insurance_pays(request)


def dropoff_name(request: GetQuoteRequest) -> str:
    return YARD_NAME if _goes_to_yard(request) else request.dropoff_address


def _storage_days(request: GetQuoteRequest) -> int:
    if not (is_tow(request) and request.dropoff_is_our_yard):
        return 0
    return max(1, min(request.storage_days or 1, 60))


def _stops(request: GetQuoteRequest) -> list[Stop]:
    return list(request.stops or []) if is_tow(request) else []


def route_points(request: GetQuoteRequest) -> list[Point]:
    """The map points of the job, in order: the pickup, any stops, the drop-off (our yard
    when insurance pays and the caller named no other place). maps.py draws them too."""
    pickup = Point(request.pickup_lat or 0.0, request.pickup_lng or 0.0)
    if not is_tow(request):
        return [pickup, pickup]
    stops = [Point(stop.lat or 0.0, stop.lng or 0.0) for stop in _stops(request)]
    if _goes_to_yard(request):
        end = YARD
    else:
        end = Point(request.dropoff_lat or 0.0, request.dropoff_lng or 0.0)
    return [pickup, *stops, end]


def inside(lat: float, lng: float, boxes: Boxes) -> bool:
    """Whether a point is in one of the rough area boxes (save_call_details uses it too)."""
    return any(south <= lat <= north and west <= lng <= east for south, west, north, east in boxes)


def _make_said(request: GetQuoteRequest) -> str:
    """The make, as the dispatcher repeats it: plain words only and kept short, because
    this text goes into the agent's instructions. "unknown" and the like is no make."""
    if _placeholder(request.vehicle_make):
        return "vehicle"
    return plain_words(request.vehicle_make, longest=30) or "vehicle"


DONT_KNOW_WORDS = {"i don't know", "i dont know", "don't know", "dont know", "not sure", "no idea"}


def _placeholder(text: str) -> bool:
    """Empty, or a word the agent uses for "nothing here" ("unknown", "N/A", "not sure")."""
    said = text.strip().lower().rstrip(".!? ")
    return said in NOT_SAID or said in DONT_KNOW_WORDS


def _details(request: GetQuoteRequest) -> str:
    """What get_quote was asked, without the conversation so far (it can be long) and
    without the caller's phone number, which a price never needs. A long number inside any
    other text keeps only its last 4 digits, except in an address, a date or a vehicle."""
    asked = request.model_dump(
        exclude={"said_so_far", "what_if", "caller_phone"}, exclude_none=True
    )
    return json.dumps(hide_in_fields(asked))


def _fill_from(saved_details: str, request: GetQuoteRequest) -> GetQuoteRequest:
    """A what-if sends only what changes. Everything else comes from the saved job."""
    saved = json.loads(saved_details)
    sent = request.model_dump(exclude_unset=True, exclude_none=True)
    changed = {name: value for name, value in sent.items() if value != ""}
    # A new place without its own coordinates must not keep the old place's ones.
    for place in ("pickup", "dropoff"):
        new_address = changed.get(f"{place}_address")
        if new_address and new_address != saved.get(f"{place}_address"):
            # None, not left out: the pickup's coordinates are a required field.
            saved[f"{place}_lat"] = None
            saved[f"{place}_lng"] = None
    return GetQuoteRequest.model_validate({**saved, **changed})


async def _wait_until(moment: float) -> None:
    remaining = moment - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(remaining)


# ---------------------------------------------------------------- apply_discount


async def apply_discount(
    request: ApplyDiscountRequest, database: Database, timing: Timing | None = None
) -> ApplyDiscountAnswer:
    timing = timing or Timing()
    started = time.monotonic()
    try:
        async with asyncio.timeout(timing.database_seconds):
            answer, wait = await _discount(request, database, timing)
    except Exception:
        # The discount may still have been saved, so asking again is safe: a second try
        # finds it and says the same numbers (as "already discounted", with a shorter hold).
        logger.exception("apply_discount failed")
        answer, wait = _discount_retry_answer(), 0
    logger.info(
        "apply_discount ok=%s need=%s off=%s", answer.ok, answer.need, answer.discount_amount
    )
    await _wait_until(started + wait)
    return answer


async def _discount(
    request: ApplyDiscountRequest, database: Database, timing: Timing
) -> tuple[ApplyDiscountAnswer, float]:
    if not request.favor_answer.strip():
        return ApplyDiscountAnswer(
            ok=False,
            need="favor",
            message_for_agent=(
                "Nothing came off yet. First ask your favor as its own reply, with no tool, "
                f'and wait for their answer: "{FAVOR}" Then use apply_discount again with '
                "what they answered in favor_answer."
            ),
        ), 0
    if not request.conversation_id:
        # Without the call's id no price was saved, so asking get_quote again can't help.
        return _price_stands_answer(), timing.no_discount_seconds
    saved = await database.last_quote(request.conversation_id, request.job or 1)
    if saved is None:
        return ApplyDiscountAnswer(
            ok=False,
            need="quote",
            message_for_agent="There's no price to discount yet. Get a price with get_quote first.",
        ), 0

    first = saved.price_cents
    if saved.discount_cents is not None:
        off = saved.discount_cents
        return _discount_answer(first, off, already=True), timing.no_discount_seconds

    off = discount(first)
    job = request.job or 1
    if off > 0 and await database.give_discount(request.conversation_id, job, first, off):
        return _discount_answer(first, off, already=False), timing.discount_seconds
    # Two requests at once (a retry): the other one just gave it, so say the same numbers.
    again = await database.last_quote(request.conversation_id, job)
    if again and again.discount_cents is not None and again.price_cents == first:
        return _discount_answer(first, again.discount_cents, already=False), timing.discount_seconds
    if again and again.price_cents != first:
        # get_quote saved a new price for this job meanwhile: the discount must use that one.
        return ApplyDiscountAnswer(
            ok=False,
            need="retry",
            message_for_agent="The price just changed. Use apply_discount again right away.",
        ), 0
    return ApplyDiscountAnswer(
        ok=True,
        discount=False,
        first_price=whole_dollars(first),
        new_price=whole_dollars(first),
        message_for_agent=(
            'First say "Hey, you still there?" and wait for them. Then say: "Thanks for '
            f"holding. That's the best price I can do on this one, {dollars(first)}. "
            'Would you like me to dispatch a driver?" Never say "good news" here.'
        ),
    ), timing.no_discount_seconds


def _price_stands_answer() -> ApplyDiscountAnswer:
    return ApplyDiscountAnswer(
        ok=False,
        discount=False,
        message_for_agent=(
            'First say "Hey, you still there?" and wait for them. Then say: "Thanks for '
            "holding. I couldn't get a lower price approved right now, so the price I gave "
            'you stands. Would you like me to dispatch a driver?" Never say "good news" here.'
            + IN_THEIR_LANGUAGE
        ),
    )


def _discount_retry_answer() -> ApplyDiscountAnswer:
    return ApplyDiscountAnswer(
        ok=False,
        need="retry",
        message_for_agent=(
            "The discount check didn't finish. Use apply_discount once more with the same "
            "favor_answer. If it fails again, say: \"Thanks for holding. I couldn't get a "
            'lower price approved right now, so the price I gave you stands."' + IN_THEIR_LANGUAGE
        ),
    )


def _discount_answer(first: Cents, off: Cents, already: bool) -> ApplyDiscountAnswer:
    line = (
        f"Good news. I was able to take off {dollars(off)}, so that brings it from "
        f"{dollars(first)} down to {dollars(first - off)}. Would you like me to dispatch a driver?"
    )
    note = " This price was already discounted once; it can't go lower." if already else ""
    return ApplyDiscountAnswer(
        ok=True,
        discount=True,
        first_price=whole_dollars(first),
        new_price=whole_dollars(first - off),
        discount_amount=whole_dollars(off),
        message_for_agent=(
            'First say "Hey, you still there?" (with their name if you have it) and wait for '
            f'them. Then say: "{line}"{note}{IN_THEIR_LANGUAGE}'
        ),
    )

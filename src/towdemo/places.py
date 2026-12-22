"""find_place: turns what the caller said into a real place the dispatcher can read back.

In order:
1. Turn away things that aren't places ("my house", nothing at all), with no lookup.
2. Ask Google. Cross streets go to Geocoding in three spellings at the same time;
   anything else goes to Places Text Search. When the caller already said where
   the car is going, the pickup and the drop-off are looked up at the same time.
   Every request is counted against the call's and the day's Google budget first
   (budget.py), and a call with no id gets no lookups at all.
3. Every lookup has its own deadline (`Timing.lookup_seconds`), so the tool always
   answers well before ElevenLabs gives up at 20 seconds.
4. Check the area: BSV Towing picks up only in Los Angeles County.
   Drop-offs can be anywhere in California.
5. Write the dispatcher's next words in `message_for_agent`, built from what
   Google found, so she never reads back a place no lookup gave her.
6. Remember every place the answer gives, for this call, so get_quote only prices
   places that really came from find_place.
"""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Literal

from towdemo.budget import CallBudget
from towdemo.database import Database, FoundSpot
from towdemo.google import (
    BudgetSpentError,
    GoogleMaps,
    GoogleRefusedError,
    HttpError,
    Place,
    Point,
)
from towdemo.models import FindPlaceAnswer, FindPlaceRequest, FoundPlace
from towdemo.spoken import (
    corner_streets,
    distance_words,
    is_corner,
    miles_between,
    plain_words,
    say_place,
    spell_out,
)

logger = logging.getLogger(__name__)

HOME_BASE = Point(34.0522, -118.2437)
"""Downtown Los Angeles. Pickup searches lean toward places around here."""

SERVICE_AREA = "Los Angeles County"
SERVICE_STATE = "CA"


@dataclass(frozen=True)
class Timing:
    lookup_seconds: float = 8.0
    """The longest one lookup may take, Google's answer included."""

    least_seconds: float = 4.0
    """The shortest time the tool takes, so the dispatcher's "one sec, let me look
    that up" is finished before the answer arrives. A city question skips it."""

    remember_seconds: float = 2.0
    """The longest saving the found places may take, after the lookup."""


Outcome = Literal[
    "found",
    "several_corners",
    "city",
    "street",
    "name_differs",
    "none",
    "outside_state",
    "down",
    "slow",
    "call_limit",
    "day_limit",
]
Kind = Literal["business", "address", "corner", "nearest"]


@dataclass(frozen=True)
class Lookup:
    """What one search found, before it's turned into words."""

    outcome: Outcome
    places: tuple[Place, ...] = ()
    kind: Kind = "business"
    street_said: str = ""


# ---------------------------------------------------------------- the tool


async def find_place(
    request: FindPlaceRequest,
    google: GoogleMaps,
    database: Database,
    timing: Timing | None = None,
) -> FindPlaceAnswer:
    timing = timing or Timing()
    started = time.monotonic()

    refusal = refuse(request)
    if refusal:
        return refusal

    if request.conversation_id:
        budget = CallBudget(database, request.conversation_id)
        answer, lookups = await _look_up(request, google.for_call(budget), timing)
        if not await _remember(database, request.conversation_id, answer, lookups, timing):
            # A place get_quote can't check would be refused there ("look it up first"),
            # over and over. "The map isn't loading, one more try" is honest, and ends.
            answer = single_answer(request.role, Lookup("down"), None)
    else:
        # The agent's tool settings always fill in the call's id. Without it there's no
        # budget to count against and nothing to remember the place for, so no lookup.
        logger.error("find_place got no conversation_id; check the tool's settings")
        answer = single_answer(request.role, Lookup("down"), None)

    logger.info(
        "find_place role=%s found=%s ms=%d",
        request.role,
        answer.found,
        (time.monotonic() - started) * 1000,
    )
    if answer.vague != "city":
        await _wait_until(started + timing.least_seconds)
    return answer


async def _look_up(
    request: FindPlaceRequest, google: GoogleMaps, timing: Timing
) -> tuple[FindPlaceAnswer, list[Lookup]]:
    """The answer, and what each search found (to remember the places it gives)."""
    near = _near_point(request)
    if request.nearest and near:
        lookup = await _with_deadline(_find_nearest(google, request.query, near), timing)
        return nearest_answer(lookup, request.query, near), [lookup]
    if request.role == "pickup" and request.dropoff_query.strip():
        # Both at the same time: the slower of the two sets the waiting time, not their sum.
        pickup_search = _search(google, request.query, bool(request.cross_streets), HOME_BASE)
        dropoff_search = _search(google, request.dropoff_query, False, HOME_BASE)
        pickup, dropoff = await asyncio.gather(
            _with_deadline(pickup_search, timing), _with_deadline(dropoff_search, timing)
        )
        return both_answer(pickup, dropoff), [pickup, dropoff]
    lookup = await _with_deadline(
        _search(google, request.query, bool(request.cross_streets), near or HOME_BASE),
        timing,
    )
    return single_answer(request.role, lookup, near), [lookup]


async def _remember(
    database: Database,
    conversation_id: str,
    answer: FindPlaceAnswer,
    lookups: list[Lookup],
    timing: Timing,
) -> bool:
    """Keeps every place the answer gives the agent, for this call only.

    False if that failed: then the agent must not get the places, because get_quote
    would refuse to price them.
    """
    spots = found_spots(answer, lookups)
    if not spots:
        return True
    try:
        async with asyncio.timeout(timing.remember_seconds):
            await database.remember_places(conversation_id, spots)
    except Exception:
        logger.exception("find_place: couldn't remember the places it found")
        return False
    return True


def found_spots(answer: FindPlaceAnswer, lookups: list[Lookup]) -> list[FoundSpot]:
    """The map points the answer gives the agent, each marked in or out of the pickup area.

    Only the answer's own points count: a place Google found but the answer left out
    (like a pickup outside the county) never becomes a place the agent may use.
    """
    by_point = {(place.lat, place.lng): place for lookup in lookups for place in lookup.places}
    given = [*(answer.places or []), *(answer.dropoff_places or [])]
    given += [place for place in (answer.pickup, answer.dropoff) if place is not None]
    spots: dict[tuple[float, float], FoundSpot] = {}
    for found in given:
        place = by_point.get((found.lat, found.lng))
        if place is not None:
            spots[(found.lat, found.lng)] = FoundSpot(found.lat, found.lng, in_service_area(place))
    return list(spots.values())


PLACEHOLDERS = {
    "",
    "unknown",
    "none",
    "n/a",
    "here",
    "home",
    "my home",
    "my house",
    "the house",
    "my place",
    "my driveway",
    "driveway",
    "the car",
}


def refuse(request: FindPlaceRequest) -> FindPlaceAnswer | None:
    """Turns away a lookup that can't work, before anything is sent to Google."""
    query = request.query.strip().lower().rstrip(".")
    if query in PLACEHOLDERS:
        where = "the car is" if request.role == "pickup" else "it's going"
        return FindPlaceAnswer(
            ok=False,
            found=0,
            message_for_agent=(
                "That's not a place I can look up. Ask where "
                f"{where}: a street address, the closest cross streets, or a business nearby."
            ),
        )
    if request.nearest and (request.role == "pickup" or _near_point(request) is None):
        return FindPlaceAnswer(
            ok=False,
            found=0,
            message_for_agent=(
                "The closest place is measured from the car, so confirm the pickup first. "
                "Then look up the closest one with role dropoff, nearest true, and the "
                "pickup's near_lat and near_lng."
            ),
        )
    return None


# ---------------------------------------------------------------- searching


async def _with_deadline(search: Awaitable[Lookup], timing: Timing) -> Lookup:
    """Runs one search with a stopwatch. Too slow or refused: a plain answer, never a crash."""
    try:
        async with asyncio.timeout(timing.lookup_seconds):
            return await search
    except TimeoutError:
        logger.warning("find_place: Google was too slow")
        return Lookup("slow")
    except BudgetSpentError as error:
        logger.warning("find_place: %s", error)
        return Lookup("day_limit" if error.whole_day else "call_limit")
    except (GoogleRefusedError, HttpError) as error:
        logger.warning("find_place: Google refused or failed: %s", error)
        return Lookup("down")
    except Exception:
        # Anything else (a dropped connection, an answer in an odd shape) is "down" too,
        # so the dispatcher always gets her next words instead of a crashed tool.
        logger.exception("find_place: the lookup failed")
        return Lookup("down")


async def _search(google: GoogleMaps, query: str, cross_streets: bool, near: Point) -> Lookup:
    if cross_streets:
        corner = split_corner(query)
        if corner:
            return await _find_corner(google, *corner, near=near)
    return classify(query, await google.text_search(query, near))


async def _find_corner(google: GoogleMaps, a: str, b: str, city: str, near: Point) -> Lookup:
    """Finds the corner of two streets, in at most two rounds of searches.

    Round 1: Google answers "A & B", "A and B" and "B & A" differently, so it asks all
    three at the same time.

    Round 2, only if round 1 found no corner: bare names often need their street type
    ("Pico and Western" fails, "W Pico Blvd & Western Ave" works). Round 1 usually
    brings back one of the streets with its full name, so round 2 tries that name with
    the common street types for the other one, again all at the same time.

    The read-back always uses the city Google gives, never only the one the caller
    said, so a corner in the next city over is never confirmed in the wrong city.
    """
    suffix = f", {city}" if city else ""
    first_round = [f"{a} & {b}", f"{a} and {b}", f"{b} & {a}"]
    places = await _geocode_all(google, [spelling + suffix for spelling in first_round])
    corners = _corners(places)
    if not corners:
        second_round = _with_street_types(a, b, places)
        if second_round:
            places = await _geocode_all(google, [guess + suffix for guess in second_round])
            corners = _corners(places)

    found = sorted(corners, key=lambda place: miles_between(near, place.point))
    if not found:
        return Lookup("none", kind="corner")
    if city:
        in_city = [place for place in found if _is_in(place, city)]
        return Lookup("found", ((in_city or found)[0],), kind="corner")
    if len({place.city for place in found}) > 1:
        return Lookup("several_corners", tuple(found[:4]), kind="corner")
    return Lookup("found", (found[0],), kind="corner")


async def _geocode_all(google: GoogleMaps, spellings: list[str]) -> list[Place]:
    """Asks Geocoding for every spelling at the same time and puts the answers together.

    One failed spelling doesn't matter; if all of them fail, the error goes up.
    """
    answers = await asyncio.gather(
        *(google.geocode(spelling) for spelling in spellings), return_exceptions=True
    )
    places: list[Place] = []
    failures: list[BaseException] = []
    for answer in answers:
        if isinstance(answer, BaseException):
            failures.append(answer)
        else:
            places.extend(answer)
    if failures and len(failures) == len(spellings):
        raise failures[0]
    return places


def _corners(places: list[Place]) -> list[Place]:
    """The corners among the places, each once ("A & B" and "B & A" are the same corner)."""
    corners: dict[tuple[str, frozenset[str]], Place] = {}
    for place in places:
        if is_corner(place) and place.state == SERVICE_STATE:
            streets = frozenset(street.strip().lower() for street in place.name.split("&"))
            corners.setdefault((place.city.lower(), streets), place)
    return list(corners.values())


STREET_TYPES = ("Ave", "St", "Blvd")


def _with_street_types(a: str, b: str, places: list[Place]) -> list[str]:
    """Round 2 guesses: 'W Pico Blvd & Western Ave', 'W Pico Blvd & Western St', ..."""
    known_a, known_b = _full_street_name(a, places), _full_street_name(b, places)
    if not known_a and not known_b:
        return []
    firsts = [known_a] if known_a else _typed(a)
    seconds = [known_b] if known_b else _typed(b)
    return [f"{first} & {second}" for first in firsts for second in seconds]


def _typed(street: str) -> list[str]:
    if STREET_WORD.search(street):
        return [street]
    return [f"{street} {street_type}" for street_type in STREET_TYPES]


def _full_street_name(said: str, places: list[Place]) -> str:
    """The full name Google gave a street the caller said: 'Pico' -> 'W Pico Blvd'."""
    said_words = _words(said)
    for place in places:
        is_street = "route" in place.types and place.state == SERVICE_STATE
        if is_street and said_words and said_words <= _words(place.name):
            return place.name
    return ""


async def _find_nearest(google: GoogleMaps, what: str, near: Point) -> Lookup:
    places = await google.text_search(
        what,
        near,
        radius_meters=25_000,
        nearest_first=True,
        open_now=needs_open_now(what),
        max_results=10,
    )
    in_state = [place for place in places if place.state == SERVICE_STATE]
    in_state.sort(key=lambda place: miles_between(near, place.point))
    if not in_state:
        return Lookup("none", kind="nearest")
    return Lookup("found", tuple(in_state[:3]), kind="nearest")


# ---------------------------------------------------------------- deciding what was found

CORNER_START = re.compile(r"^(the\s+)?(corner|cross\s+streets|intersection)\s+of\s+", re.I)
STREET_WORD = re.compile(
    r"\b(st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|way|pl|place|ln|lane|ct|court|"
    r"pkwy|parkway|hwy|highway)\b",
    re.I,
)
AREA_TYPES = {
    "locality",
    "sublocality",
    "neighborhood",
    "postal_code",
    "colloquial_area",
    "administrative_area_level_1",
    "administrative_area_level_2",
    "administrative_area_level_3",
}
EXACT_TYPES = {
    "street_address",
    "premise",
    "subpremise",
    "point_of_interest",
    "establishment",
    "intersection",
    "route",
}
FIX_IT_NOW = ("mechanic", "repair", "auto shop", "tire", "gas", "fuel", "service station")


def split_corner(query: str) -> tuple[str, str, str] | None:
    """'Sunset and Vine, Hollywood' -> ('Sunset', 'Vine', 'Hollywood')."""
    streets, _, city = query.partition(",")
    streets = CORNER_START.sub("", streets.strip())
    parts = re.split(r"\s+and\s+|\s*&\s*", streets, maxsplit=1, flags=re.I)
    if len(parts) != 2 or not all(part.strip() for part in parts):
        return None
    return parts[0].strip(), parts[1].strip(), city.strip()


def house_number(query: str) -> str:
    """The house number of an address like '4200 Marigold Blvd', or '' for anything else.

    '24 Hour Fitness' starts with a number too, so an address also needs a street word.
    """
    match = re.match(r"\s*(\d+[a-z]?)\s", query, re.I)
    return match.group(1) if match and STREET_WORD.search(query) else ""


def needs_open_now(what: str) -> bool:
    """A place to fix it now must be open now. A dealership or body shop can be closed."""
    return any(word in what.lower() for word in FIX_IT_NOW)


def classify(query: str, places: list[Place]) -> Lookup:
    """Decides what kind of answer Google's results make."""
    in_state = [place for place in places if place.state == SERVICE_STATE]
    if places and not in_state:
        return Lookup("outside_state", (places[0],))

    kind: Kind = "business"
    number = house_number(query)
    if number:
        # "421 Main Court" must never come back as a courthouse at 200 Main.
        kind = "address"
        in_state = [place for place in in_state if place.street_number == number]
    if not in_state:
        return Lookup("none", kind=kind)

    top = in_state[0]
    if _is_area(top) and _names_match(query, top.name):
        return Lookup("city", (top,))
    if "route" in top.types and not top.street_number and not _is_business(top):
        return Lookup("street", (top,))
    if not number and _is_street_name(query) and not _shares_words(query, top.name):
        # "Marigold Boulevard" brings back a pharmacy on it: the caller named the street, not that.
        return Lookup("street", (top,), street_said=query.partition(",")[0].strip())
    if kind == "business" and not _shares_words(query, f"{top.name} {top.address}", half=True):
        # Google always offers something, even for a name it doesn't know.
        return Lookup("name_differs", (top,))
    return Lookup("found", tuple(in_state[:3]), kind=kind)


def in_service_area(place: Place) -> bool:
    """BSV Towing picks up in Los Angeles County. Google names the county in the address."""
    return place.county == SERVICE_AREA


SMALL_WORDS = {"the", "a", "an", "on", "at", "in", "by", "near", "of", "and", "to", "ca"}


def _words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    return {w for w in words if w not in SMALL_WORDS and not STREET_WORD.fullmatch(w)}


def _shares_words(query: str, found: str, half: bool = False) -> bool:
    """Do the caller's words show up in what Google found? With `half`, at least half of them."""
    asked = _words(query)
    if not asked:
        return True
    shared = asked & _words(found)
    return len(shared) * 2 >= len(asked) if half else bool(shared)


def _is_street_name(query: str) -> bool:
    """'Sunset Boulevard' or 'West Pico Blvd, Los Angeles': a street name and nothing else."""
    words = query.partition(",")[0].split()
    return 1 < len(words) <= 4 and bool(STREET_WORD.fullmatch(words[-1]))


def _is_area(place: Place) -> bool:
    types = set(place.types)
    return bool(types & AREA_TYPES) and not types & EXACT_TYPES


def _is_business(place: Place) -> bool:
    return bool({"establishment", "point_of_interest"} & set(place.types))


def _is_in(place: Place, city: str) -> bool:
    return any(area.lower() == city.lower() for area in (place.city, *place.areas))


def _names_match(query: str, name: str) -> bool:
    asked = re.sub(r"[^a-z ]", "", query.lower()).replace(" california", "").strip()
    return bool(name) and asked == name.lower()


def _near_point(request: FindPlaceRequest) -> Point | None:
    """A stop or drop-off is searched around the confirmed pickup. A pickup never is."""
    if request.role == "pickup" or request.near_lat is None or request.near_lng is None:
        return None
    return Point(request.near_lat, request.near_lng)


async def _wait_until(moment: float) -> None:
    remaining = moment - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(remaining)


# ---------------------------------------------------------------- the dispatcher's next words

# These words are tested on the live agent (see "Ten test calls" in the main README). Only
# telling it "never ask again" wasn't enough: it still asked callers for a car they had
# described in their first sentence. Sending it back to their words, with an example, was.
NEXT_DETAIL = (
    "read the caller's own words about this job again, from their first sentence on, and skip "
    "everything they already said: the car (year, make and model), its color, what's wrong, "
    "neutral. Ask only the first thing they never said, and use get_quote right away when "
    'nothing is missing. Example for a tow: "My blue 2016 Jetta died" gives the car, the color '
    "and what's wrong, so only neutral is left (your steps say who never gets that question, "
    "like an electric car, a flat tire, a crash or any service that isn't a tow). Listen for "
    "neutral when they say what's wrong: if they say it rolls, or that it is or goes in "
    "neutral, that's answered too: never ask it, and with nothing else missing your next reply "
    "is get_quote."
)

NEXT_STEP = {
    "pickup": (
        "After their yes: only a Tow or an Accident has a drop-off, and a fresh Accident "
        "gets the full coverage question first (with full coverage, no drop-off question). "
        "If they already said where it's going (a fresh Accident: only once they've "
        "answered the full coverage question), look that up now with find_place (role "
        "dropoff, near_lat and "
        "near_lng from this place), with a short line in the same reply. If they haven't, "
        'your next question is where it\'s going, like "And where are we taking it?". '
        "Any other service has no drop-off: " + NEXT_DETAIL
    ),
    "dropoff": "After their yes: " + NEXT_DETAIL,
    "stop": (
        "After their yes: keep this stop, in order, for get_quote and save_call_details. "
        "Then look up the final drop-off (role dropoff) if it isn't looked up yet, or ask "
        "for it."
    ),
}


def single_answer(role: str, lookup: Lookup, near: Point | None) -> FindPlaceAnswer:
    if role == "pickup":
        lookup = _for_pickup(lookup)
    if lookup.outcome == "found":
        return _found_answer(role, lookup, near)
    if lookup.outcome == "city":
        return _city_answer(role, lookup.places[0])
    if lookup.outcome == "street":
        place = lookup.places[0]
        if plain_words(lookup.street_said):
            street = f"{spell_out(plain_words(lookup.street_said))} in {place.city}"
        else:
            street = say_place(place)
        return FindPlaceAnswer(
            ok=True,
            found=0,
            vague="street",
            message_for_agent=(
                f"That's a whole street ({street}), not a spot on it. Ask: \"Do you know the "
                'house number, or the closest cross street?"'
            ),
        )
    if lookup.outcome == "name_differs":
        place = lookup.places[0]
        if role == "pickup" and not in_service_area(place):
            return _miss_answer(Lookup("none"))
        said = say_place(place)
        return FindPlaceAnswer(
            ok=True,
            found=1,
            name_differs=True,
            places=[_found(place, near)],
            say_as=said,
            message_for_agent=(
                "The closest match has a different name than what the caller said. Ask, never "
                f"confirm: \"I'm seeing {said}. Is that the one you mean?\" If yes, that's the "
                "confirmed place. If no, ask them to spell the name."
            ),
        )
    if lookup.outcome == "several_corners":
        corner = corner_streets(lookup.places[0])
        cities = " and in ".join(place.city for place in lookup.places)
        return FindPlaceAnswer(
            ok=True,
            found=len(lookup.places),
            places=[_found(place, near, with_say=True) for place in lookup.places],
            message_for_agent=(
                f'That corner is in more than one city. Ask: "I see {corner} in {cities}. '
                'Which one is it?" Their pick counts as their yes, with no new lookup.'
            ),
        )
    if lookup.outcome == "outside_state":
        return FindPlaceAnswer(
            ok=True,
            found=0,
            out_of_area=True,
            message_for_agent=(
                "That place is outside California, outside the area we cover. Say: \"That's "
                "outside the area we cover, so we can't do that one. Anything else I can help "
                'you with?"'
            ),
        )
    if lookup.outcome == "down":
        return FindPlaceAnswer(
            ok=True,
            found=0,
            lookup_down=True,
            message_for_agent=(
                "The map lookup isn't working on our side; never blame the caller. Say: "
                '"Sorry, my map isn\'t loading right now. One more try." and use find_place '
                "once more with the same words. If it fails again, apologize and say the demo "
                "line can't look up places right now."
            ),
        )
    if lookup.outcome in ("call_limit", "day_limit"):
        return limit_answer(whole_day=lookup.outcome == "day_limit")
    if lookup.outcome == "slow":
        return FindPlaceAnswer(
            ok=False,
            found=0,
            slow=True,
            message_for_agent=(
                'That isn\'t back yet. Say one short line, like "Still looking, one sec.", '
                "then use find_place again with the same words. If it's slow a second time, "
                "apologize and ask for the closest cross streets instead."
            ),
        )
    return _miss_answer(lookup)


def limit_answer(whole_day: bool) -> FindPlaceAnswer:
    """The Google budget is spent: for this call, or for the whole demo today."""
    if whole_day:
        line = (
            "Sorry, the demo line has used up today's map lookups, so I can't look up "
            "places right now. Please try again tomorrow."
        )
    else:
        line = (
            "Sorry, this demo call can't look up any more places. You're welcome to start "
            "a new demo call."
        )
    return FindPlaceAnswer(
        ok=False,
        found=0,
        limit_reached="day" if whole_day else "call",
        message_for_agent=(
            "Don't use find_place again in this call: the demo's map lookups are used up. "
            f'Say: "{line}" Then say goodbye inside end_call.'
        ),
    )


def _for_pickup(lookup: Lookup) -> Lookup:
    """A pickup corner found in several cities: only the ones in the service area count.

    Still in more than one city: ask which. All in one city: the closest is the corner.
    None left gets the outside-the-area answer.
    """
    if lookup.outcome != "several_corners":
        return lookup
    inside = tuple(place for place in lookup.places if in_service_area(place))
    if len({place.city for place in inside}) > 1:
        return Lookup("several_corners", inside, kind="corner")
    return Lookup("found", inside[:1] or lookup.places[:1], kind="corner")


def _found_answer(role: str, lookup: Lookup, near: Point | None) -> FindPlaceAnswer:
    places = list(lookup.places)
    if role == "pickup":
        inside = [place for place in places if in_service_area(place)]
        if not inside:
            return _outside_answer(places[0])
        places = inside

    first = places[0]
    said = say_place(first)
    away = f", {distance_words(miles_between(near, first.point))} from the car" if near else ""
    if is_corner(first):
        said_here = f"{'you at ' if role == 'pickup' else ''}the cross streets of {said}"
        how = "Confirm it as cross streets with the city (no state), never as an address: "
    else:
        said_here = said
        how = "Read it back word for word, with the city and never the state: "

    line = {
        "pickup": f"Let me confirm with you, I have {said_here}. Is that correct?",
        "dropoff": f"I've got {said_here}{away}. Is that correct?",
        "stop": f"So the stop is {said_here}{away}. Is that it?",
    }[role]
    message = f'{how}"{line}"'
    if len(places) > 1:
        others = " and ".join(f'"{say_place(place)}"' for place in places[1:])
        message += (
            f" The other matches are {others}: if the caller isn't sure it's the first one, "
            'say where these are too and ask which one. A pick like "the second one" counts '
            "as their yes, with no new lookup."
        )
    message += " " + NEXT_STEP[role]

    return FindPlaceAnswer(
        ok=True,
        found=len(places),
        places=[_found(place, near) for place in places],
        say_as=said,
        cross_say=said_here if is_corner(first) else None,
        message_for_agent=message,
    )


def _outside_answer(place: Place) -> FindPlaceAnswer:
    said = say_place(place)
    return FindPlaceAnswer(
        ok=True,
        found=0,
        out_of_area=True,
        out_of_service_area=True,
        # No coordinates: a place we don't serve must never reach get_quote.
        say_as=said,
        message_for_agent=(
            "That place is outside Los Angeles County, the only area BSV Towing picks up "
            f"in. Check the spot first: \"I'm showing that at {said}, and that's outside the "
            'area we cover. Is that where the car is?" If yes: "We only cover Los Angeles '
            "County, so we can't get a truck out there. Anything else I can help you with?\" "
            "No price and no booking. If no, ask where the car is."
        ),
    )


def _city_answer(role: str, place: Place) -> FindPlaceAnswer:
    city = place.name
    if role != "pickup":
        return FindPlaceAnswer(
            ok=True,
            found=0,
            vague="city",
            message_for_agent=(
                f"That's a whole city. Ask where in {city} it's going: a street address, a "
                "business or the closest cross streets."
            ),
        )
    if in_service_area(place):
        return FindPlaceAnswer(
            ok=True,
            found=0,
            vague="city",
            covered=True,
            message_for_agent=(
                f'Answer right away: "Yes, we cover {city}." (or "Yep, we go out to {city}."). '
                f"Then ask whereabouts in {city} the car is: a street address, a business or "
                "the closest cross streets."
            ),
        )
    if place.county:
        return FindPlaceAnswer(
            ok=True,
            found=0,
            vague="city",
            covered=False,
            message_for_agent=(
                f"{city} is outside Los Angeles County, the only area BSV Towing picks up "
                f"in. Say: \"Sorry, we only cover Los Angeles County, so we can't get a truck "
                f'out to {city}. Anything else I can help you with?"'
            ),
        )
    return FindPlaceAnswer(
        ok=True,
        found=0,
        vague="city",
        message_for_agent=(
            f"Whether we cover it depends on the exact spot. Ask whereabouts in {city} the car "
            "is: a street address, a business or the closest cross streets."
        ),
    )


def _miss_answer(lookup: Lookup) -> FindPlaceAnswer:
    if lookup.kind == "corner":
        message = (
            "Say: \"Hmm, I'm not finding that corner. Is there a business or an address right "
            'there?" Never ask for the cross streets again.'
        )
    elif lookup.kind == "address":
        message = (
            'Keep the house number and ask for the street again: "Sorry, what was the street '
            'name again?" If it misses a second time, ask them to spell the street.'
        )
    elif lookup.kind == "nearest":
        message = "Nothing like that came up near the car. Ask where they'd like it taken instead."
    else:
        message = (
            "Say: \"Hmm, that's not coming up for me. Could you say the name again, or the "
            'closest cross streets?" If it misses a second time, ask them to spell it.'
        )
    return FindPlaceAnswer(ok=True, found=0, message_for_agent=message)


def nearest_answer(lookup: Lookup, what: str, near: Point) -> FindPlaceAnswer:
    if lookup.outcome != "found":
        return single_answer("dropoff", lookup, near)
    first = lookup.places[0]
    said = say_place(first)
    away = distance_words(miles_between(near, first.point))
    open_now = " that's open now" if needs_open_now(what) else ""
    # The caller's own words are never repeated here: this text is the agent's instructions.
    message = (
        f'The closest match{open_now} is {said}, {away} from the car. Offer it: "The closest '
        f"one I'm showing is {said}, {away} away. Want it taken there?\" Their yes is the "
        "confirmed drop-off."
    )
    if len(lookup.places) > 1:
        others = " and ".join(
            f'"{say_place(place)}" ({distance_words(miles_between(near, place.point))})'
            for place in lookup.places[1:]
        )
        message += f" If they want another one, the next closest are {others}."
    message += " " + NEXT_STEP["dropoff"]
    return FindPlaceAnswer(
        ok=True,
        found=len(lookup.places),
        places=[_found(place, near, with_say=True) for place in lookup.places],
        say_as=said,
        message_for_agent=message,
    )


def both_answer(pickup: Lookup, dropoff: Lookup) -> FindPlaceAnswer:
    """The caller gave both places at once, and both were looked up at the same time."""
    for lookup in (pickup, dropoff):
        if lookup.outcome in ("call_limit", "day_limit"):
            # With the lookups used up, neither place can be settled in this call.
            return limit_answer(whole_day=lookup.outcome == "day_limit")
    pickup = _for_pickup(pickup)
    pickup_answer = single_answer("pickup", pickup, None)
    # Only one clear place in the service area can be read back together with the drop-off.
    # Anything else (several matches, a different name, outside the area) is settled first.
    inside = [place for place in pickup.places if in_service_area(place)]
    if pickup.outcome != "found" or len(inside) != 1:
        if pickup_answer.out_of_area or pickup_answer.out_of_service_area:
            return pickup_answer  # no drop-off to look up for a place we don't serve
        pickup_answer.message_for_agent += (
            " About the drop-off: once the pickup is confirmed, look the drop-off up with "
            "find_place (role dropoff, with the pickup's near_lat and near_lng)."
        )
        return pickup_answer

    start = inside[0]
    if dropoff.outcome != "found":
        pickup_answer.message_for_agent += (
            " About the drop-off: it didn't come up as one clear place. After their yes to "
            "the pickup, look it up again with find_place (role dropoff, with this place's "
            "near_lat and near_lng)."
        )
        return pickup_answer

    end = dropoff.places[0]
    pickup_said = _said_for_both(start)
    dropoff_said = _said_for_both(end)
    message = (
        'Read both back word for word, with the cities and never the state: "Let me confirm '
        f"with you, I have the pickup at {pickup_said}, and the drop-off at {dropoff_said}. "
        'Are both of those correct?"'
    )
    others = [_found(place, start.point, with_say=True) for place in dropoff.places[1:]]
    if others:
        names = " and ".join(f'"{place.say_as}"' for place in others)
        message += (
            f" The drop-off also matched {names}: if the caller isn't sure about the first "
            "one, say where these are too and ask which one."
        )
    message += " " + NEXT_STEP["dropoff"]
    return FindPlaceAnswer(
        ok=True,
        found=2,
        both=True,
        pickup=_found(start, None),
        dropoff=_found(end, start.point),
        dropoff_places=others or None,
        say_as={"pickup": say_place(start), "dropoff": say_place(end)},
        message_for_agent=message,
    )


def _said_for_both(place: Place) -> str:
    said = say_place(place)
    return f"the cross streets of {said}" if is_corner(place) else said


def _found(place: Place, near: Point | None, with_say: bool = False) -> FoundPlace:
    return FoundPlace(
        name=place.name,
        address=place.address,
        lat=place.lat,
        lng=place.lng,
        say_as=say_place(place) if with_say else None,
        how_far_from_the_car=distance_words(miles_between(near, place.point)) if near else None,
    )

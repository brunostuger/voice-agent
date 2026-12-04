"""How a place is said out loud by the dispatcher.

Google writes "6801 Hollywood Blvd, Los Angeles, CA 90028, USA". A person on the
phone says "6801 Hollywood Boulevard in Los Angeles": short words spelled out,
the city kept, and no state, zip code or suite number.
"""

import math
import re

from towdemo.google import Place, Point

# Short forms Google uses in addresses, and how they're said.
STREET_WORDS = {
    "ave": "Avenue",
    "blvd": "Boulevard",
    "cir": "Circle",
    "ct": "Court",
    "dr": "Drive",
    "fwy": "Freeway",
    "hwy": "Highway",
    "ln": "Lane",
    "pkwy": "Parkway",
    "pl": "Place",
    "rd": "Road",
    "sq": "Square",
    "ter": "Terrace",
    "trl": "Trail",
}
COMPASS_WORDS = {
    "n": "North",
    "s": "South",
    "e": "East",
    "w": "West",
    "ne": "Northeast",
    "nw": "Northwest",
    "se": "Southeast",
    "sw": "Southwest",
}
# A suite or unit is never said ("#200", "Ste 4", "Suite 100", "Unit B").
UNIT = re.compile(r"\s*(#\s*\w+|\b(ste|suite|unit|apt)\.?\s+\w+)\s*$", re.IGNORECASE)


def plain_words(text: str, longest: int = 40) -> str:
    """The caller's own words, made safe to repeat in the agent's instructions: letters,
    digits, spaces, hyphens and apostrophes only, and kept short."""
    kept = re.sub(r"[^A-Za-z0-9 '-]", " ", text)
    return " ".join(kept.split())[:longest].strip()


def spell_out(street: str) -> str:
    """'W Burbank Blvd' -> 'West Burbank Boulevard', 'St Andrews Pl' -> 'Saint Andrews Place'."""
    words = UNIT.sub("", street).replace(".", "").split()
    said: list[str] = []
    for index, word in enumerate(words):
        key = word.lower()
        is_last = index == len(words) - 1
        if key == "st":
            # "St" is "Street" at the end ("Vine St") and "Saint" before a name ("St Andrews").
            next_is_compass = not is_last and words[index + 1].lower() in COMPASS_WORDS
            said.append("Street" if is_last or next_is_compass else "Saint")
        elif key in COMPASS_WORDS and (_starts_the_street(words, index) or is_last):
            said.append(COMPASS_WORDS[key])
        elif key in STREET_WORDS:
            said.append(STREET_WORDS[key])
        else:
            said.append(word)
    return " ".join(said)


def _starts_the_street(words: list[str], index: int) -> bool:
    """True for the first word after any house number: the 'N' in '1622 N Western Ave'."""
    return all(word[:1].isdigit() for word in words[:index])


def is_corner(place: Place) -> bool:
    return "intersection" in place.types


def corner_streets(place: Place) -> str:
    """'Sunset Blvd & Vine St' -> 'Sunset Boulevard and Vine Street'."""
    streets = place.name.split("&")
    return " and ".join(spell_out(street.strip()) for street in streets)


def street_line(place: Place) -> str:
    """The house number and street, said out loud: '2800 East Observatory Road'."""
    if place.street:
        return f"{place.street_number} {spell_out(place.street)}".strip()
    first_part = place.address.split(",")[0]
    return spell_out(first_part) if first_part[:1].isdigit() else ""


def say_place(place: Place) -> str:
    """The words the dispatcher uses to read a place back.

    A business or landmark: 'Griffith Observatory on 2800 East Observatory Road in Los Angeles'.
    An address: '6801 Hollywood Boulevard in Los Angeles'. A corner: 'Sunset Boulevard
    and Vine Street in Los Angeles'. A city: 'Burbank'.
    """
    if is_corner(place):
        core = corner_streets(place)
    else:
        line = street_line(place)
        name = place.name.strip()
        name_is_the_address = not name or _same_words(spell_out(name), line) or name[:1].isdigit()
        name_is_the_street = bool(name) and _same_words(spell_out(place.street), name)
        if name_is_the_street:
            core = name  # "Santa Monica Pier", never "Santa Monica Pier on 200 Santa Monica Pier"
        elif line and not name_is_the_address:
            core = f"{name} on {line}"
        else:
            core = line or name
    if place.city and not _same_words(core, place.city):
        return f"{core} in {place.city}"
    return core


def miles_between(a: Point, b: Point) -> float:
    """Straight-line distance in miles (the haversine formula)."""
    earth_radius_miles = 3958.8
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    d_lat = lat2 - lat1
    d_lng = math.radians(b.lng - a.lng)
    h = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2
    return 2 * earth_radius_miles * math.asin(math.sqrt(h))


def distance_words(miles: float) -> str:
    """Distances are said in words, never with decimals: 'about 6 miles'."""
    if miles < 1:
        return "less than a mile"
    rounded = round(miles)
    return "about a mile" if rounded == 1 else f"about {rounded} miles"


def _same_words(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()

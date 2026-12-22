"""Google Maps Platform, the four services the demo uses.

- Places API (New) Text Search: finds a business, a landmark, an address or a city.
- Geocoding API: finds a corner (two streets that cross).
- Routes API: measures the driving distance of a tow, for get_quote, and gives the line of
  the route, for the job card's map.
- Maps Static API: draws the job card's map as a picture (see maps.py).

Every request goes through `GoogleHttp`, a tiny interface. On Cloudflare it's the
Worker's own fetch (workers_fetch.py); in the tests it's a fake that answers with
saved Google responses, so the tests need no internet and no key.

Every request also has its own deadline (`REQUEST_SECONDS`). A slow answer
raises TimeoutError instead of keeping the caller waiting.

Every request must be counted first by a `Meter` (budget.py), so one call, or one
busy day, can't use up Google's daily quota for everyone. Without one, nothing is sent.
"""

import asyncio
import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol

JsonObject = dict[str, Any]

TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

STATIC_MAP_URL = "https://maps.googleapis.com/maps/api/staticmap"

# Only the total distance and the line of the route. No traffic, and at most 10 stops on
# the way, keeps every route in Google's cheapest "Essentials" price level. (get_quote
# sends at most 5.)
ROUTE_FIELD_MASK = "routes.distanceMeters,routes.polyline.encodedPolyline"
MAX_STOPS = 10

MOST_LINE_POINTS = 200
"""The most points kept of a route's line. A drive across California comes with thousands,
too many for the web address of a map (Google allows 16,384 characters), and on a picture
this small nobody could see the difference."""

# Only fields from Google's "Text Search Pro" price level. Asking for opening
# hours would move every search to the pricier "Enterprise" level, which has a
# fifth of the free monthly searches.
FIELD_MASK = ",".join(
    [
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.types",
        "places.addressComponents",
    ]
)

REQUEST_SECONDS = 5.0
"""The longest we wait for one answer from Google."""

# A box around Los Angeles County, used to point Geocoding at the right area.
# It only nudges the results; the county check in places.py decides what's in.
LA_COUNTY_BOUNDS = "33.70,-118.95|34.82,-117.64"


class HttpError(Exception):
    """A web request came back with an error status or an answer that isn't JSON."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


class GoogleRefusedError(Exception):
    """Google said no: a bad or blocked key, or a daily quota used up."""


type Params = list[tuple[str, str]]
"""Settings in a web address, as pairs, because some come more than once."""

type Api = Literal["text_search", "geocode", "routes", "static_map"]
"""The four Google services, each with its own budget."""


class BudgetSpentError(Exception):
    """Our own budget said no before anything was sent to Google."""

    def __init__(self, api: Api, whole_day: bool) -> None:
        scope = "the whole demo today" if whole_day else "this call"
        super().__init__(f"No {api} requests left for {scope}")
        self.api = api
        self.whole_day = whole_day
        """True when the whole demo used up the day's budget, False when only this call did."""


class Meter(Protocol):
    """Counts one request to a Google service, before it's sent."""

    async def spend(self, api: Api) -> None:
        """Raises BudgetSpentError when there's nothing left to spend."""
        ...


class HttpClient(Protocol):
    """The only way this code reaches the internet."""

    async def get_json(self, url: str, params: dict[str, str]) -> JsonObject: ...

    async def post_json(
        self, url: str, body: JsonObject, headers: dict[str, str]
    ) -> JsonObject: ...


@dataclass(frozen=True)
class Picture:
    """A picture from the internet, with what the answer's headers said about it."""

    content: bytes
    kind: str
    """Its content type, like "image/png"."""
    warning: str = ""
    """What Google says went wrong while drawing a map. The map then has an error on it."""


class GoogleHttp(HttpClient, Protocol):
    """What GoogleMaps needs: JSON like everyone else, and pictures for the maps."""

    async def get_picture(self, url: str, params: Params) -> Picture: ...


@dataclass(frozen=True)
class Point:
    lat: float
    lng: float


@dataclass(frozen=True)
class Route:
    """A drive on the roads."""

    meters: int
    line: tuple[Point, ...]
    """The route's line, to draw on a map: at most `MOST_LINE_POINTS`. Empty when Google
    gave none that makes sense."""


@dataclass(frozen=True)
class Place:
    """One result from Google, with the address parts find_place needs."""

    name: str
    address: str
    lat: float
    lng: float
    types: tuple[str, ...]
    street_number: str = ""
    street: str = ""
    city: str = ""
    county: str = ""
    state: str = ""
    country: str = ""
    areas: tuple[str, ...] = ()
    """Every city, neighborhood and area name the place belongs to ("Los Angeles", "Hollywood")."""

    @property
    def point(self) -> Point:
        return Point(self.lat, self.lng)


class NotCountedError(Exception):
    """Google was asked something without a meter to count it. Nothing was sent."""


class GoogleMaps:
    """Asks Google for places. Turns its answers into `Place` objects.

    Every request is counted by the `meter` first, and refused once the budget is
    spent. Without a meter, every request is refused: the tools get one for each call
    with `for_call`, so no code can reach Google without counting.
    """

    def __init__(self, http: GoogleHttp, api_key: str, meter: Meter | None = None) -> None:
        self._http = http
        self._api_key = api_key
        self._meter = meter

    def for_call(self, meter: Meter) -> GoogleMaps:
        """The same Google, with every request counted by `meter`."""
        return GoogleMaps(self._http, self._api_key, meter)

    async def _spend(self, api: Api) -> None:
        if self._meter is None:
            raise NotCountedError(f"{api} was asked without a budget")
        await self._meter.spend(api)

    async def text_search(
        self,
        query: str,
        near: Point,
        radius_meters: float = 50_000,
        nearest_first: bool = False,
        open_now: bool = False,
        max_results: int = 5,
    ) -> list[Place]:
        """Places (New) Text Search, leaning toward places around `near`."""
        body: JsonObject = {
            "textQuery": query[:200],
            "regionCode": "US",
            "languageCode": "en",
            "pageSize": max_results,
            "locationBias": {
                "circle": {
                    "center": {"latitude": near.lat, "longitude": near.lng},
                    "radius": radius_meters,
                }
            },
        }
        if nearest_first:
            body["rankPreference"] = "DISTANCE"
        if open_now:
            body["openNow"] = True
        headers = {"X-Goog-Api-Key": self._api_key, "X-Goog-FieldMask": FIELD_MASK}
        await self._spend("text_search")
        try:
            async with asyncio.timeout(REQUEST_SECONDS):
                answer = await self._http.post_json(TEXT_SEARCH_URL, body, headers)
        except HttpError as error:
            if error.status in (400, 401, 403, 429):
                raise GoogleRefusedError(str(error)) from error
            raise
        return [_place_from_text_search(item) for item in answer.get("places", [])]

    async def geocode(self, address: str) -> list[Place]:
        """Geocoding API, limited to the US and nudged toward LA County."""
        params = {
            "address": address[:200],
            "components": "country:US",
            "bounds": LA_COUNTY_BOUNDS,
            "region": "us",
            "language": "en",
            "key": self._api_key,
        }
        await self._spend("geocode")
        async with asyncio.timeout(REQUEST_SECONDS):
            answer = await self._http.get_json(GEOCODE_URL, params)
        status = answer.get("status", "")
        if status == "ZERO_RESULTS":
            return []
        if status != "OK":
            raise GoogleRefusedError(f"Geocoding said {status}")
        return [_place_from_geocode(item) for item in answer.get("results", [])]

    async def driving_route(self, points: list[Point]) -> Route | None:
        """Routes API: the drive from the first point to the last, through the ones in
        between: its meters and its line. None when Google finds no road route."""
        if len(points) < 2:
            raise ValueError("A route needs a start and an end")
        stops = points[1:-1][:MAX_STOPS]
        body: JsonObject = {
            "origin": _waypoint(points[0]),
            "destination": _waypoint(points[-1]),
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_UNAWARE",
        }
        if stops:
            body["intermediates"] = [_waypoint(point) for point in stops]
        headers = {"X-Goog-Api-Key": self._api_key, "X-Goog-FieldMask": ROUTE_FIELD_MASK}
        await self._spend("routes")
        try:
            async with asyncio.timeout(REQUEST_SECONDS):
                answer = await self._http.post_json(ROUTES_URL, body, headers)
        except HttpError as error:
            if error.status in (400, 401, 403, 429):
                raise GoogleRefusedError(str(error)) from error
            raise
        routes = answer.get("routes", [])
        if not routes or "distanceMeters" not in routes[0]:
            return None
        # The price only needs the meters, so a missing or odd line never stops it.
        return Route(int(routes[0]["distanceMeters"]), _route_line(routes[0]))

    async def draw_map(self, params: Params) -> Picture:
        """Maps Static API: a map as a picture. Raises GoogleRefusedError when Google says
        no, and also when it draws a map with an error on it (a pin picture it couldn't
        fetch, for example): it answers 200 then, with the reason in a header."""
        await self._spend("static_map")
        try:
            async with asyncio.timeout(REQUEST_SECONDS):
                picture = await self._http.get_picture(
                    STATIC_MAP_URL, [*params, ("key", self._api_key)]
                )
        except HttpError as error:
            if error.status in (400, 401, 403, 429):
                raise GoogleRefusedError(str(error)) from error
            raise
        if picture.warning:
            raise GoogleRefusedError(f"The map has an error on it: {picture.warning[:200]}")
        if picture.kind != "image/png" or not picture.content:
            raise GoogleRefusedError(f"The map isn't a PNG picture: {picture.kind[:50]!r}")
        return picture


def _route_line(route: JsonObject) -> tuple[Point, ...]:
    """The line of a route from Google's answer, or nothing when it doesn't read."""
    try:
        points = decode_line(route["polyline"]["encodedPolyline"])
    except KeyError, TypeError, ValueError:
        return ()
    return thin_out(points, MOST_LINE_POINTS)


def decode_line(encoded: str) -> list[Point]:
    """Google packs a route's line into a short text (its "encoded polyline" format): each
    number is how far the next point is from the one before, in 100,000ths of a degree, cut
    into 5-bit pieces, each written as one character. This unpacks it.

    Raises ValueError when the text isn't such a line.
    """
    numbers: list[int] = []
    value = shift = 0
    for letter in encoded:
        piece = ord(letter) - 63
        if not 0 <= piece < 64:
            raise ValueError("Not a route line")
        value |= (piece & 31) << shift
        shift += 5
        if piece < 32:  # the last piece of this number; its lowest bit says "negative"
            numbers.append(~(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
    if shift or len(numbers) % 2:
        raise ValueError("The route line stops in the middle")
    points: list[Point] = []
    lat = lng = 0
    for step_lat, step_lng in zip(numbers[::2], numbers[1::2], strict=True):
        lat += step_lat
        lng += step_lng
        if abs(lat) > 90 * 100_000 or abs(lng) > 180 * 100_000:
            raise ValueError("The route line leaves the Earth")
        points.append(Point(lat / 100_000, lng / 100_000))
    return points


def thin_out(points: list[Point], most: int) -> tuple[Point, ...]:
    """At most `most` of the points, evenly picked, always with the first and the last."""
    if len(points) <= most:
        return tuple(points)
    last = len(points) - 1
    return tuple(points[index * last // (most - 1)] for index in range(most))


def _waypoint(point: Point) -> JsonObject:
    return {"location": {"latLng": {"latitude": point.lat, "longitude": point.lng}}}


def clean_text(text: object, longest: int = 100) -> str:
    """Text from Google, made safe to put in the agent's instructions.

    Business owners write their own names on Google Maps, so a name could hold quote
    marks, line breaks or a whole sentence meant for the agent. Only letters, digits,
    spaces and the marks names and addresses use (& , . # ( ) / - and both kinds of
    apostrophe, as in Denny's) are kept, spaces are tidied, and the length is capped.
    """
    kept = re.sub(r"[^\w\s&'\u2019,.#()/-]", " ", str(text))
    return " ".join(kept.split())[:longest].strip()


def _place_from_text_search(item: JsonObject) -> Place:
    parts = _parts(item.get("addressComponents", []), "longText", "shortText")
    location = item.get("location", {})
    return Place(
        name=clean_text(item.get("displayName", {}).get("text", "")),
        address=clean_text(item.get("formattedAddress", ""), longest=200),
        lat=float(location.get("latitude", 0.0)),
        lng=float(location.get("longitude", 0.0)),
        types=tuple(item.get("types", [])),
        **parts,
    )


def _place_from_geocode(item: JsonObject) -> Place:
    parts = _parts(item.get("address_components", []), "long_name", "short_name")
    location = item.get("geometry", {}).get("location", {})
    address = clean_text(item.get("formatted_address", ""), longest=200)
    return Place(
        name=address.split(",")[0],
        address=address,
        lat=float(location.get("lat", 0.0)),
        lng=float(location.get("lng", 0.0)),
        types=tuple(item.get("types", [])),
        **parts,
    )


AREA_TYPES = ("locality", "sublocality", "neighborhood", "administrative_area_level_3")


def _parts(components: list[JsonObject], long_key: str, short_key: str) -> dict[str, Any]:
    """Picks the street, city, county, state and country out of Google's address parts."""
    found: dict[str, Any] = {}
    wanted = {
        "street_number": ("street_number", long_key),
        "route": ("street", long_key),
        "locality": ("city", long_key),
        "administrative_area_level_2": ("county", long_key),
        "administrative_area_level_1": ("state", short_key),
        "country": ("country", short_key),
    }
    for component in components:
        for kind in component.get("types", []):
            if kind in wanted:
                field, key = wanted[kind]
                found.setdefault(field, clean_text(component.get(key, "")))
    areas = [
        clean_text(component.get(long_key, ""))
        for component in components
        if any(kind in AREA_TYPES for kind in component.get("types", []))
    ]
    found["areas"] = tuple(areas)
    # Some places have no city ("locality"), only a neighborhood or an area.
    if "city" not in found and areas:
        found["city"] = areas[0]
    return found

"""A fake Google for the tests: it answers with real Google answers saved in google_answers/.

Each answer is saved under the words that were searched, so a test that searches
"Griffith Observatory" gets exactly what Google said for "Griffith Observatory".
A route is saved under its points, like "34.0612,-118.2212 to 34.0234,-118.5012".
google_answers/record.py makes the files. The line of a route is made up here (Google
allows keeping a real one for 30 days at most). A map is a made-up tiny picture, and the
fake remembers what each map was asked to show.
"""

import asyncio
import json
import re
from pathlib import Path

from towdemo.google import (
    GEOCODE_URL,
    ROUTE_FIELD_MASK,
    ROUTES_URL,
    STATIC_MAP_URL,
    TEXT_SEARCH_URL,
    GoogleMaps,
    HttpError,
    JsonObject,
    Params,
    Picture,
)

ANSWERS = Path(__file__).parent / "google_answers"
AXES = ("latitude", "longitude")

NO_MAP = Picture(b"\x89PNG made up for a test", "image/png")
"""What the fake answers for every map, unless a test sets another picture."""


MADE_UP_POINTS = 250
"""How many points a made-up route line has: more than the app keeps, so it's thinned out."""


def pack_line(points: list[tuple[int, int]]) -> str:
    """Packs points (in 100,000ths of a degree) into Google's route line format: the
    opposite of decode_line in google.py."""
    text = ""
    before = (0, 0)
    for point in points:
        for here, last in zip(point, before, strict=True):
            step = here - last
            value = ~(step << 1) if step < 0 else step << 1
            while value >= 32:
                text += chr((value & 31 | 32) + 63)
                value >>= 5
            text += chr(value + 63)
        before = point
    return text


def made_up_line(body: JsonObject) -> str:
    """A straight line from the start of a Routes request to its end, as Google packs it."""
    start, end = (
        [round(body[name]["location"]["latLng"][axis] * 100_000) for axis in AXES]
        for name in ("origin", "destination")
    )
    last = MADE_UP_POINTS - 1
    return pack_line(
        [
            (
                start[0] + (end[0] - start[0]) * index // last,
                start[1] + (end[1] - start[1]) * index // last,
            )
            for index in range(MADE_UP_POINTS)
        ]
    )


def answer_file(url: str, searched: str) -> Path:
    """'Sunset & Vine' sent to Geocoding -> google_answers/geocode--sunset-vine.json"""
    service = {GEOCODE_URL: "geocode", ROUTES_URL: "route"}.get(url, "text-search")
    name = re.sub(r"[^a-z0-9]+", "-", searched.lower()).strip("-")
    return ANSWERS / f"{service}--{name}.json"


def route_words(body: JsonObject) -> str:
    """The points of a Routes request, rounded to about 10 meters: 'A to B to C'."""
    waypoints = [body["origin"], *body.get("intermediates", []), body["destination"]]
    points = [waypoint["location"]["latLng"] for waypoint in waypoints]
    return " to ".join(f"{point['latitude']:.4f},{point['longitude']:.4f}" for point in points)


class SavedGoogle:
    """Answers like Google did when the answers were recorded. Never touches the internet."""

    def __init__(self, delay_seconds: float = 0.0, status: int = 200) -> None:
        self.delay_seconds = delay_seconds
        self.status = status
        self.searched: list[str] = []
        self.text_search_bodies: list[JsonObject] = []
        self.route_bodies: list[JsonObject] = []
        self.maps: list[Params] = []
        self.picture = NO_MAP

    async def get_json(self, url: str, params: dict[str, str]) -> JsonObject:
        return await self._answer(url, params["address"])

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        if url == ROUTES_URL:
            # Only the distance and the line, with no traffic: Google's cheapest Routes price level.
            assert headers["X-Goog-FieldMask"] == ROUTE_FIELD_MASK
            assert body["routingPreference"] == "TRAFFIC_UNAWARE"
            self.route_bodies.append(body)
            answer = await self._answer(url, route_words(body))
            for route in answer["routes"]:
                route["polyline"] = {"encodedPolyline": made_up_line(body)}
            return answer
        assert url == TEXT_SEARCH_URL
        # Opening hours would move every search to Google's pricier level.
        assert "currentOpeningHours" not in headers["X-Goog-FieldMask"]
        self.text_search_bodies.append(body)
        return await self._answer(url, str(body["textQuery"]))

    async def get_picture(self, url: str, params: Params) -> Picture:
        assert url == STATIC_MAP_URL
        self.maps.append(params)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.status != 200:
            raise HttpError(self.status, "made-up error for a test")
        return self.picture

    async def _answer(self, url: str, searched: str) -> JsonObject:
        self.searched.append(searched)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.status != 200:
            raise HttpError(self.status, "made-up error for a test")
        path = answer_file(url, searched)
        if not path.exists():
            raise FileNotFoundError(f"No saved Google answer for {searched!r}: run record.py")
        answer: JsonObject = json.loads(path.read_text())
        return answer


def saved_google(**options: float | int) -> tuple[GoogleMaps, SavedGoogle]:
    """A GoogleMaps that reads saved answers, plus the fake, to see what was searched."""
    fake = SavedGoogle(**options)  # type: ignore[arg-type]
    return GoogleMaps(fake, api_key="test-key"), fake

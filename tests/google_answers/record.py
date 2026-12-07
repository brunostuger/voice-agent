"""Saves Google's real answers for the test places, so the tests can replay them offline.

Run it again only when the searches change:  uv run python tests/google_answers/record.py
Only the drives (Google Routes):             uv run python tests/google_answers/record.py --routes
It needs GOOGLE_MAPS_API_KEY in .env (the key is read, never printed or saved).
It makes about 40 Google requests, well inside the free monthly amount.
They use the same key as the live demo but aren't counted in the demo's own budget
(budget.py), so they come off Google's daily quota first: run it on a quiet day.
"""

import asyncio
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from saved_google import answer_file, route_words  # noqa: E402
from sqlite_d1 import SqliteD1  # noqa: E402
from towdemo.database import D1Database  # noqa: E402
from towdemo.google import GEOCODE_URL, ROUTES_URL, Api, GoogleMaps, JsonObject, Point  # noqa: E402
from towdemo.models import FindPlaceRequest  # noqa: E402
from towdemo.places import Timing, find_place  # noqa: E402

# Near Griffith Observatory, for the drop-off searches.

# Every search the tests use. Each one runs through find_place, exactly as on a call.
SEARCHES = [
    FindPlaceRequest(role="pickup", query="Griffith Observatory"),
    FindPlaceRequest(role="pickup", query="Costco"),
    FindPlaceRequest(role="pickup", query="6801 Hollywood Blvd"),
    FindPlaceRequest(role="pickup", query="421 Wigglewump Court"),
    FindPlaceRequest(role="pickup", query="Blorptastic Wigglewump Emporium"),
    FindPlaceRequest(role="pickup", query="Burbank"),
    FindPlaceRequest(role="pickup", query="Anaheim"),
    FindPlaceRequest(role="pickup", query="Disneyland"),
    FindPlaceRequest(role="pickup", query="Space Needle"),
    FindPlaceRequest(role="pickup", query="Sunset Boulevard"),
    FindPlaceRequest(role="pickup", query="Sunset and Vine", cross_streets=True),
    FindPlaceRequest(role="pickup", query="Pico and Western", cross_streets=True),
    FindPlaceRequest(role="pickup", query="Pico and Western, Santa Monica", cross_streets=True),
    FindPlaceRequest(role="pickup", query="Wigglewump and Blorp", cross_streets=True),
    FindPlaceRequest(
        role="dropoff", query="Santa Monica Pier", near_lat=34.1184, near_lng=-118.3004
    ),
    FindPlaceRequest(role="dropoff", query="Pasadena", near_lat=34.1184, near_lng=-118.3004),
    FindPlaceRequest(
        role="dropoff", query="auto repair shop", nearest=True, near_lat=34.1184, near_lng=-118.3004
    ),
    FindPlaceRequest(role="pickup", query="Dodger Stadium", dropoff_query="Santa Monica Pier"),
]

# Every drive the get_quote tests measure, with Google Routes.
DODGER_STADIUM = Point(34.073851, -118.2399583)
SANTA_MONICA_PIER = Point(34.0082821, -118.4987585)
GRIFFITH_OBSERVATORY = Point(34.1184341, -118.3003935)
HOLLYWOOD_BLVD = Point(34.1024501, -118.3399853)
PASADENA = Point(34.1476527, -118.144302)
YARD = Point(34.0013, -118.2148)
ROUTES = [
    [DODGER_STADIUM, SANTA_MONICA_PIER],
    [GRIFFITH_OBSERVATORY, HOLLYWOOD_BLVD, SANTA_MONICA_PIER],
    [DODGER_STADIUM, YARD],
    [GRIFFITH_OBSERVATORY, PASADENA],
]


class RecordingHttpClient:
    """Sends real requests from this computer and saves each answer next to this file."""

    async def get_json(self, url: str, params: dict[str, str]) -> JsonObject:
        answer = _send(urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}"))
        _save(url, params["address"], answer)
        return answer

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json", **headers},
            method="POST",
        )
        answer = _send(request)
        _save(url, route_words(body) if url == ROUTES_URL else str(body["textQuery"]), answer)
        return answer


def _send(request: urllib.request.Request) -> JsonObject:
    request.add_header("user-agent", "brunostuger-demo-recorder/1.0")
    with urllib.request.urlopen(request, timeout=10) as response:
        answer: JsonObject = json.loads(response.read())
    return answer


def _save(url: str, searched: str, answer: JsonObject) -> None:
    path = answer_file(url, searched)
    path.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
    kind = {GEOCODE_URL: "Geocoding", ROUTES_URL: "Routes"}.get(url, "Text Search")
    print(f"saved {kind}: {searched!r} -> {path.relative_to(ROOT)}")


def _read_key() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "GOOGLE_MAPS_API_KEY" and value.strip():
            return value.strip().strip('"')
    raise SystemExit("GOOGLE_MAPS_API_KEY is missing from .env")


class CountNothing:
    """A meter that lets every request through. Only for recording, never in the app."""

    async def spend(self, api: Api) -> None:
        return None


async def main() -> None:
    google = GoogleMaps(RecordingHttpClient(), _read_key(), CountNothing())
    # A throwaway database in memory, for find_place's Google budget and memory.
    database = D1Database(SqliteD1())
    # "--routes" records only the drives, leaving the place searches as they are.
    for number, search in enumerate([] if "--routes" in sys.argv else SEARCHES):
        # Each search as its own made-up call, so no single call's budget runs out.
        search = search.model_copy(update={"conversation_id": f"conv_record{number:03}"})
        answer = await find_place(search, google, database, Timing(least_seconds=0))
        print(f"   find_place found={answer.found}: {answer.message_for_agent[:90]}...")
    for points in ROUTES:
        meters = await google.driving_meters(points)
        print(f"   driving_meters: {meters}")


if __name__ == "__main__":
    asyncio.run(main())

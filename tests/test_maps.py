"""Tests for the job card's map: the route line from Google, what a map shows, and what
Google is asked to draw."""

from dataclasses import replace
from typing import Any
from urllib.parse import urlencode

import pytest
from hypothesis import given
from hypothesis import strategies as st

from saved_google import ANSWERS, NO_MAP, SavedGoogle, pack_line
from towdemo import quotes
from towdemo.google import (
    MOST_LINE_POINTS,
    GoogleMaps,
    GoogleRefusedError,
    HttpError,
    NotCountedError,
    Picture,
    Point,
    decode_line,
    thin_out,
)
from towdemo.maps import CAR_ICON, FLAG_ICON, JobMap, job_map, picture_request
from towdemo.models import MAX_STOPS, GetQuoteRequest, PriceBreakdown

LONGEST_ADDRESS = 16_384
"""The most characters Google allows in the web address of a map."""

DODGER_STADIUM = Point(34.0612, -118.24)
SANTA_MONICA_PIER = Point(34.0101, -118.4962)
ON_THE_WAY = Point(34.0512, -118.3812)
LINE = [(34.06, -118.22), (34.04, -118.3), (34.01, -118.49)]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def trip(**fields: Any) -> GetQuoteRequest:
    return GetQuoteRequest.model_validate(
        {
            "reason": "Tow",
            "pickup_address": "Dodger Stadium",
            "pickup_lat": DODGER_STADIUM.lat,
            "pickup_lng": DODGER_STADIUM.lng,
            "dropoff_address": "Santa Monica Pier",
            "dropoff_lat": SANTA_MONICA_PIER.lat,
            "dropoff_lng": SANTA_MONICA_PIER.lng,
            **fields,
        }
    )


def plan(route: list[tuple[float, float]] | None = None) -> PriceBreakdown:
    return PriceBreakdown(meters=28_500, lines=[], route=LINE if route is None else route)


def the_map(*args: Any) -> JobMap:
    found = job_map(*args)
    assert found is not None
    return found


# ---------------------------------------------------------------- the route line


def test_googles_own_example_line_is_unpacked() -> None:
    # The worked example in Google's description of the format.
    assert decode_line("_p~iF~ps|U_ulLnnqC_mqNvxq`@") == [
        Point(38.5, -120.2),
        Point(40.7, -120.95),
        Point(43.252, -126.453),
    ]


@given(
    st.lists(st.tuples(st.integers(-9_000_000, 9_000_000), st.integers(-18_000_000, 18_000_000)))
)
def test_any_line_packed_googles_way_is_unpacked_to_the_same_points(
    points: list[tuple[int, int]],
) -> None:
    assert decode_line(pack_line(points)) == [
        Point(lat / 100_000, lng / 100_000) for lat, lng in points
    ]


def test_no_route_line_from_google_is_kept_in_the_repo() -> None:
    # Google allows keeping one for 30 days at most, and a file in git stays forever.
    saved = list(ANSWERS.glob("route--*.json"))
    assert saved
    assert not [path.name for path in saved if "polyline" in path.read_text().lower()]


@pytest.mark.parametrize("broken", ["_p~iF", "_p~iF~ps|", "_p~iF ps|U", "é", "~~~~~~~~~~~~~~N?"])
def test_text_that_isnt_a_line_is_refused(broken: str) -> None:
    with pytest.raises(ValueError):
        decode_line(broken)


@given(st.text(max_size=60))
def test_any_text_is_unpacked_to_points_on_earth_or_refused(text: str) -> None:
    try:
        points = decode_line(text)
    except ValueError:
        return
    assert all(abs(point.lat) <= 90 and abs(point.lng) <= 180 for point in points)


@given(st.integers(0, 5_000), st.integers(2, 300))
def test_a_thinned_line_keeps_its_ends_and_its_order(count: int, most: int) -> None:
    points = [Point(index, 0) for index in range(count)]
    kept = thin_out(points, most)
    assert len(kept) == min(count, most)
    assert list(kept) == sorted(set(kept), key=lambda point: point.lat)
    if points:
        assert (kept[0], kept[-1]) == (points[0], points[-1])


# ---------------------------------------------------------------- what a map shows


def test_a_tow_shows_the_route_from_the_pickup_to_the_drop_off() -> None:
    drawn = the_map(trip(), plan())
    assert drawn.points == (DODGER_STADIUM, SANTA_MONICA_PIER)
    assert drawn.line == tuple(Point(lat, lng) for lat, lng in LINE)


def test_stops_are_on_the_map_in_order() -> None:
    stop = {"address": "Pico and Western", "lat": ON_THE_WAY.lat, "lng": ON_THE_WAY.lng}
    drawn = the_map(trip(stops=[stop]), plan())
    assert drawn.points == (DODGER_STADIUM, ON_THE_WAY, SANTA_MONICA_PIER)


def test_a_crash_insurance_pays_for_is_drawn_to_our_yard() -> None:
    crash = trip(
        accident=True,
        full_coverage=True,
        dropoff_address="",
        dropoff_lat=None,
        dropoff_lng=None,
    )
    assert the_map(crash, plan()).points[-1] == quotes.YARD


def test_roadside_help_shows_only_where_the_car_is() -> None:
    drawn = the_map(trip(reason="Jump Start"), plan(route=[]))
    assert drawn == JobMap((DODGER_STADIUM,), ())


def test_nothing_is_drawn_when_it_isnt_sure() -> None:
    assert job_map(None, plan()) is None
    assert job_map(trip(), None) is None
    assert job_map(trip(), plan(route=[])) is None  # priced before route lines were saved
    assert job_map(trip(dropoff_lat=None), plan()) is None
    assert job_map(trip(stops=[{"address": "somewhere"}]), plan()) is None
    assert job_map(trip(reason="Jump Start", pickup_lat=None), plan(route=[])) is None


def test_another_trip_gets_another_version() -> None:
    drawn = the_map(trip(), plan())
    assert drawn.version == the_map(trip(), plan()).version
    assert drawn.version != replace(drawn, line=drawn.line[:2]).version
    assert drawn.version != replace(drawn, points=(DODGER_STADIUM, ON_THE_WAY)).version


# ---------------------------------------------------------------- what Google is asked


def test_a_tow_asks_for_the_car_the_flag_the_stops_and_the_line() -> None:
    drawn = JobMap((DODGER_STADIUM, ON_THE_WAY, SANTA_MONICA_PIER), (DODGER_STADIUM, ON_THE_WAY))
    asked = picture_request(drawn)
    assert [value for name, value in asked if name == "markers"] == [
        f"scale:2|icon:{CAR_ICON}|34.06120,-118.22120",
        "size:mid|color:0x1a73e8|label:1|34.05120,-118.38120",
        f"scale:2|icon:{FLAG_ICON}|34.01010,-118.49620",
    ]
    settings = dict(asked)
    assert settings["path"] == ("weight:5|color:0x1a73e8ff|34.06120,-118.22120|34.05120,-118.38120")
    # Google fits the map around the pins and the line.
    assert "center" not in settings and "zoom" not in settings


def test_roadside_help_asks_for_one_car_close_up() -> None:
    asked = picture_request(JobMap((DODGER_STADIUM,), ()))
    settings = dict(asked)
    assert settings["markers"] == f"scale:2|icon:{CAR_ICON}|34.06120,-118.22120"
    assert (settings["center"], settings["zoom"]) == ("34.06120,-118.22120", "15")
    assert "path" not in settings


def test_the_longest_tow_still_fits_in_googles_longest_address() -> None:
    far = tuple(Point(-34.123456, -118.123456) for _ in range(MOST_LINE_POINTS))
    asked = picture_request(JobMap(far[: MAX_STOPS + 2], far))
    assert len(urlencode(asked)) < LONGEST_ADDRESS - 1_000  # room for the address and the key


# ---------------------------------------------------------------- Google's answer


class CountEverything:
    def __init__(self) -> None:
        self.spent: list[str] = []

    async def spend(self, api: str) -> None:
        self.spent.append(api)


@pytest.mark.anyio
async def test_a_map_is_counted_and_asked_for_with_the_key() -> None:
    fake, meter = SavedGoogle(), CountEverything()
    picture = await GoogleMaps(fake, "test-key", meter).draw_map([("size", "480x300")])
    assert picture.kind == "image/png"
    assert meter.spent == ["static_map"]
    assert fake.maps == [[("size", "480x300"), ("key", "test-key")]]


@pytest.mark.anyio
async def test_a_map_nobody_counts_is_never_asked_for() -> None:
    fake = SavedGoogle()
    with pytest.raises(NotCountedError):
        await GoogleMaps(fake, "test-key").draw_map([])
    assert fake.maps == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "answer",
    [
        replace(NO_MAP, warning="Failed to fetch image url https://example.com/car.png"),
        Picture(b"<html>", "text/html"),
        Picture(b"", "image/png"),
    ],
)
async def test_a_map_with_an_error_on_it_is_refused(answer: Picture) -> None:
    fake = SavedGoogle()
    fake.picture = answer
    with pytest.raises(GoogleRefusedError):
        await GoogleMaps(fake, "test-key", CountEverything()).draw_map([])


@pytest.mark.anyio
async def test_a_refusal_and_a_failure_are_told_apart() -> None:
    with pytest.raises(GoogleRefusedError):
        await GoogleMaps(SavedGoogle(status=403), "test-key", CountEverything()).draw_map([])
    with pytest.raises(HttpError):
        await GoogleMaps(SavedGoogle(status=500), "test-key", CountEverything()).draw_map([])

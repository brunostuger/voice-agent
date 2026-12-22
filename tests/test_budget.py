"""Tests for the Google budget (budget.py) and find_place's memory of the places it gave.

The database is SQLite in memory running the app's real SQL (sqlite_d1.py), and
Google is the saved answers in google_answers/.
"""

import asyncio
from datetime import datetime

import pytest

from saved_google import saved_google
from sqlite_d1 import SqliteD1
from towdemo import budget
from towdemo.budget import LOS_ANGELES, PER_CALL, PER_DAY, WHOLE_DAY, CallBudget, los_angeles_day
from towdemo.database import MOST_SPOTS, D1Database, FoundSpot
from towdemo.google import BudgetSpentError, NotCountedError, Point
from towdemo.models import FindPlaceAnswer, FindPlaceRequest, GetQuoteAnswer, GetQuoteRequest
from towdemo.places import Lookup, both_answer, find_place
from towdemo.places import Timing as PlaceTiming
from towdemo.quotes import Timing, get_quote

pytestmark = pytest.mark.anyio

CALL = "conv_budgettest1"
OTHER_CALL = "conv_budgettest2"
DAY = "2026-12-07"
NO_WAIT = PlaceTiming(least_seconds=0)
NO_WAITING = Timing(price_seconds=0, question_seconds=0, problem_seconds=0)
WEDNESDAY_10_AM = datetime(2026, 12, 2, 10, 0, tzinfo=LOS_ANGELES)

DODGER_STADIUM = (34.0612345, -118.2212345)
SANTA_MONICA_PIER = (34.0234567, -118.5012345)

GOOGLE_QUOTAS = {"text_search": 100, "geocode": 200, "routes": 200, "static_map": 200}
"""The daily quotas set in the Google Cloud console for this demo's project."""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def same_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs on one fixed day, so a test running at midnight never changes days."""
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: DAY)


class Office:
    """One test's database and Google, with shortcuts for both tools in one call."""

    def __init__(self, **google_options: float | int) -> None:
        self.sqlite = SqliteD1()
        self.database = D1Database(self.sqlite)
        self.google, self.fake = saved_google(**google_options)

    async def find(self, call: str = CALL, **fields: object) -> FindPlaceAnswer:
        request = FindPlaceRequest.model_validate({"conversation_id": call, **fields})
        return await find_place(request, self.google, self.database, NO_WAIT)

    async def quote(self, call: str = CALL, **fields: object) -> GetQuoteAnswer:
        return await get_quote(
            tow(call, **fields), self.google, self.database, NO_WAITING, WEDNESDAY_10_AM
        )

    def used(self, scope: str, api: str) -> int:
        row = self.sqlite.connection.execute(
            "SELECT used FROM google_use WHERE day = ? AND scope = ? AND api = ?",
            (DAY, scope, api),
        ).fetchone()
        return int(row["used"]) if row else 0

    def set_used(self, scope: str, api: str, used: int) -> None:
        self.sqlite.connection.execute(
            "INSERT OR REPLACE INTO google_use (day, scope, api, used) VALUES (?, ?, ?, ?)",
            (DAY, scope, api, used),
        )

    def remember(self, call: str, lat: float, lng: float, in_area: bool = True) -> None:
        self.sqlite.connection.execute(
            "INSERT INTO found_places (conversation_id, lat, lng, in_area) VALUES (?, ?, ?, ?)",
            (call, lat, lng, int(in_area)),
        )

    def remembered(self, call: str = CALL) -> list[tuple[float, float, int]]:
        rows = self.sqlite.connection.execute(
            "SELECT lat, lng, in_area FROM found_places WHERE conversation_id = ?", (call,)
        )
        return [(row["lat"], row["lng"], row["in_area"]) for row in rows]


def tow(call: str = CALL, **fields: object) -> GetQuoteRequest:
    """A complete tow from Dodger Stadium to Santa Monica Pier ($160 on a weekday)."""
    body: dict[str, object] = {
        "conversation_id": call,
        "reason": "Tow",
        "pickup_address": "Dodger Stadium",
        "pickup_lat": DODGER_STADIUM[0],
        "pickup_lng": DODGER_STADIUM[1],
        "dropoff_address": "Santa Monica Pier",
        "dropoff_lat": SANTA_MONICA_PIER[0],
        "dropoff_lng": SANTA_MONICA_PIER[1],
        "vehicle_year": "2015",
        "vehicle_make": "Honda",
        "vehicle_model": "Civic",
        "vehicle_color": "gray",
        "vehicle_issue": "not_starting",
        "goes_into_neutral": "yes",
    }
    body.update(fields)
    return GetQuoteRequest.model_validate({k: v for k, v in body.items() if v is not None})


# ---------------------------------------------------------------- the counting


async def test_the_budget_counts_up_to_its_limit_then_says_no() -> None:
    database = D1Database(SqliteD1())
    granted = [await database.spend_google(DAY, CALL, "geocode", 3) for _ in range(5)]
    assert granted == [True, True, True, False, False]
    # Another call, another service and another day each have their own count.
    assert await database.spend_google(DAY, OTHER_CALL, "geocode", 3)
    assert await database.spend_google(DAY, CALL, "text_search", 3)
    assert await database.spend_google("2026-12-08", CALL, "geocode", 3)
    assert not await database.spend_google(DAY, CALL, "geocode", 0)


async def test_requests_arriving_together_never_go_over_the_limit() -> None:
    database = D1Database(SqliteD1())
    granted = await asyncio.gather(
        *(database.spend_google(DAY, CALL, "geocode", 7) for _ in range(30))
    )
    assert sum(granted) == 7


async def test_a_call_over_its_own_budget_never_uses_up_the_day() -> None:
    office = Office()
    spend = CallBudget(office.database, CALL).spend
    for _ in range(PER_CALL["routes"]):
        await spend("routes")
    with pytest.raises(BudgetSpentError) as refused:
        await spend("routes")
    assert refused.value.whole_day is False
    assert office.used(CALL, "routes") == PER_CALL["routes"]
    assert office.used(WHOLE_DAY, "routes") == PER_CALL["routes"]  # the refusal took nothing


async def test_the_whole_day_runs_out_for_every_call() -> None:
    office = Office()
    office.set_used(WHOLE_DAY, "text_search", PER_DAY["text_search"])
    with pytest.raises(BudgetSpentError) as refused:
        await CallBudget(office.database, OTHER_CALL).spend("text_search")
    assert refused.value.whole_day is True


def test_a_budget_needs_a_call_id() -> None:
    with pytest.raises(ValueError):
        CallBudget(D1Database(SqliteD1()), "")


def test_the_day_starts_at_midnight_in_los_angeles() -> None:
    # los_angeles_day was imported before the fixture fixed the day, so this is the real one.
    late = datetime(2026, 12, 7, 23, 30, tzinfo=LOS_ANGELES)  # 7:30 AM on the 8th in London
    assert los_angeles_day(late) == "2026-12-07"
    assert los_angeles_day(datetime.fromisoformat("2026-12-08T08:00:00+00:00")) == "2026-12-08"


def test_our_daily_limits_stop_before_googles_quotas() -> None:
    for api, quota in GOOGLE_QUOTAS.items():
        assert PER_CALL[api] < PER_DAY[api] < quota  # type: ignore[index]


# ---------------------------------------------------------------- find_place and the budget


async def test_every_lookup_is_counted_for_the_call_and_the_day() -> None:
    office = Office()
    await office.find(role="pickup", query="Griffith Observatory")
    await office.find(role="pickup", query="Sunset and Vine", cross_streets=True)
    assert office.used(CALL, "text_search") == 1
    assert office.used(CALL, "geocode") == 3  # the three spellings of the corner
    assert office.used(WHOLE_DAY, "text_search") == 1
    assert office.used(WHOLE_DAY, "geocode") == 3


async def test_a_call_with_its_lookups_used_up_sends_nothing_to_google() -> None:
    office = Office()
    office.set_used(CALL, "text_search", PER_CALL["text_search"])
    answer = await office.find(role="pickup", query="Griffith Observatory")
    assert office.fake.searched == []
    assert answer.limit_reached == "call"
    assert not answer.ok
    assert "Don't use find_place again in this call" in answer.message_for_agent
    assert "start a new demo call" in answer.message_for_agent
    assert "goodbye inside end_call" in answer.message_for_agent
    # Another call still has its own lookups.
    other = await office.find(OTHER_CALL, role="pickup", query="Griffith Observatory")
    assert other.found == 1


async def test_a_day_with_its_lookups_used_up_says_to_try_tomorrow() -> None:
    office = Office()
    office.set_used(WHOLE_DAY, "geocode", PER_DAY["geocode"])
    answer = await office.find(role="pickup", query="Sunset and Vine", cross_streets=True)
    assert office.fake.searched == []
    assert answer.limit_reached == "day"
    assert "Please try again tomorrow" in answer.message_for_agent


async def test_a_corner_with_only_some_lookups_left_still_uses_them() -> None:
    office = Office()
    office.set_used(CALL, "geocode", PER_CALL["geocode"] - 1)
    answer = await office.find(role="pickup", query="Sunset and Vine", cross_streets=True)
    assert office.fake.searched == ["Sunset & Vine"]  # one spelling went out, two were refused
    assert office.used(CALL, "geocode") == PER_CALL["geocode"]
    assert answer.found == 1  # and that one found the corner
    assert answer.limit_reached is None


def test_both_places_at_once_with_the_budget_spent_never_ask_for_more_lookups() -> None:
    for spent in (Lookup("call_limit"), Lookup("day_limit")):
        for pickup, dropoff in ((spent, Lookup("found")), (Lookup("none"), spent)):
            answer = both_answer(pickup, dropoff)
            assert answer.limit_reached == ("day" if spent.outcome == "day_limit" else "call")
            assert "look the drop-off up" not in answer.message_for_agent
            assert "look it up again" not in answer.message_for_agent


async def test_a_lookup_without_a_call_id_never_reaches_google() -> None:
    office = Office()
    request = FindPlaceRequest(role="pickup", query="Griffith Observatory")
    answer = await find_place(request, office.google, office.database, NO_WAIT)
    assert office.fake.searched == []
    assert answer.lookup_down is True
    assert office.sqlite.connection.execute("SELECT COUNT(*) FROM google_use").fetchone()[0] == 0


async def test_a_broken_budget_check_sends_nothing_to_google() -> None:
    office = Office()
    office.sqlite.connection.execute("DROP TABLE google_use")
    answer = await office.find(role="pickup", query="Griffith Observatory")
    assert office.fake.searched == []
    assert answer.lookup_down is True


# ---------------------------------------------------------------- find_place's memory


async def test_find_place_remembers_the_places_it_gave_for_this_call_only() -> None:
    office = Office()
    answer = await office.find(
        role="pickup", query="Dodger Stadium", dropoff_query="Santa Monica Pier"
    )
    assert answer.both is True
    spots = sorted(
        (round(lat, 6), round(lng, 6), in_area) for lat, lng, in_area in office.remembered()
    )
    expected = [
        (round(lat, 6), round(lng, 6), 1) for lat, lng in (DODGER_STADIUM, SANTA_MONICA_PIER)
    ]
    assert spots == sorted(expected)
    assert office.remembered(OTHER_CALL) == []
    # Looking the same place up again keeps one copy.
    await office.find(role="pickup", query="Dodger Stadium", dropoff_query="Santa Monica Pier")
    assert len(office.remembered()) == 2


async def test_a_drop_off_outside_the_county_is_remembered_as_outside() -> None:
    office = Office()
    answer = await office.find(
        role="dropoff", query="Disneyland", near_lat=34.1434, near_lng=-118.3
    )
    assert answer.found >= 1
    assert office.remembered() and all(in_area == 0 for *_, in_area in office.remembered())


async def test_a_pickup_outside_the_county_gives_no_place_and_remembers_none() -> None:
    office = Office()
    answer = await office.find(role="pickup", query="Disneyland")
    assert answer.out_of_service_area is True
    assert office.remembered() == []


async def test_a_city_or_a_miss_remembers_nothing() -> None:
    office = Office()
    await office.find(role="pickup", query="Burbank")
    await office.find(role="pickup", query="Blorptastic Wigglewump Emporium")
    await office.find(role="pickup", query="421 Wigglewump Court")
    assert office.remembered() == []


async def test_a_place_that_could_not_be_remembered_is_never_given() -> None:
    # get_quote would refuse a place it can't find in the memory, again and again.
    # So the agent gets the honest "map isn't loading, one more try" answer instead.
    office = Office()
    office.sqlite.connection.execute("DROP TABLE found_places")
    answer = await office.find(role="pickup", query="Griffith Observatory")
    assert answer.lookup_down is True
    assert answer.found == 0
    assert not answer.places
    # A city question gives no place, so it needs no memory and still works.
    city = await office.find(role="pickup", query="Burbank")
    assert city.covered is True


async def test_only_the_answers_own_points_are_remembered() -> None:
    office = Office()
    await office.find(role="pickup", query="Costco")
    answer = await office.find(role="pickup", query="Costco")
    given = {(place.lat, place.lng) for place in answer.places or []}
    assert {(lat, lng) for lat, lng, _ in office.remembered()} == given


# ---------------------------------------------------------------- get_quote and the memory


async def test_places_find_place_gave_in_this_call_get_a_price() -> None:
    office = Office()
    await office.find(role="pickup", query="Dodger Stadium", dropoff_query="Santa Monica Pier")
    answer = await office.quote()
    assert answer.price == 160
    assert office.used(CALL, "routes") == 1
    assert office.used(WHOLE_DAY, "routes") == 1


async def test_a_place_from_another_call_is_looked_up_again() -> None:
    office = Office()
    await office.find(
        OTHER_CALL, role="pickup", query="Dodger Stadium", dropoff_query="Santa Monica Pier"
    )
    answer = await office.quote()
    assert answer.price is None
    assert answer.need == "pickup"
    assert "didn't come from find_place" in answer.message_for_agent
    assert office.fake.route_bodies == []


async def test_a_made_up_drop_off_is_looked_up_again() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    answer = await office.quote(dropoff_lat=34.05, dropoff_lng=-118.25)
    assert answer.need == "dropoff"
    assert office.fake.route_bodies == []


async def test_a_pickup_found_only_outside_the_county_is_never_priced() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM, in_area=False)
    office.remember(CALL, *SANTA_MONICA_PIER)
    answer = await office.quote()
    assert answer.need == "pickup"
    assert office.fake.route_bodies == []


async def test_a_drop_off_found_outside_the_county_is_still_a_drop_off() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER, in_area=False)  # only pickups must be inside
    answer = await office.quote()
    assert answer.price == 160


async def test_a_rounded_point_counts_but_a_place_down_the_street_does_not() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER)
    rounded = await office.quote(pickup_lat=34.0612, pickup_lng=-118.2212)  # about 10 m
    assert rounded.price == 160
    down_the_street = await office.quote(pickup_lat=34.0765, pickup_lng=-118.2212)  # 300 m
    assert down_the_street.need == "pickup"


async def test_every_stop_must_come_from_find_place_too() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER)
    answer = await office.quote(stops=[{"address": "Somewhere", "lat": 34.1, "lng": -118.3}])
    assert answer.need == "stop"


async def test_a_roadside_job_needs_only_its_pickup_and_no_route() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    answer = await office.quote(
        reason="Jump Start", dropoff_address=None, dropoff_lat=None, dropoff_lng=None
    )
    assert answer.price == 65
    assert office.fake.route_bodies == []
    assert office.used(CALL, "routes") == 0


# ---------------------------------------------------------------- get_quote and the budget


async def test_a_call_with_its_routes_used_up_gets_no_price() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER)
    office.set_used(CALL, "routes", PER_CALL["routes"])
    answer = await office.quote()
    assert answer.price is None
    assert answer.limit_reached == "call"
    assert office.fake.route_bodies == []
    assert "don't use get_quote again" in answer.message_for_agent
    assert "you can still book that one" in answer.message_for_agent
    assert "goodbye inside end_call" in answer.message_for_agent
    assert "say them in the caller's language" in answer.message_for_agent


async def test_a_day_with_its_routes_used_up_says_to_try_tomorrow() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER)
    office.set_used(WHOLE_DAY, "routes", PER_DAY["routes"])
    answer = await office.quote()
    assert answer.limit_reached == "day"
    assert "Please try again tomorrow" in answer.message_for_agent


async def test_a_broken_budget_check_sends_no_route_and_gives_no_price() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.remember(CALL, *SANTA_MONICA_PIER)
    office.sqlite.connection.execute("DROP TABLE google_use")
    answer = await office.quote()
    assert office.fake.route_bodies == []
    assert answer.price is None
    assert answer.lookup_down is True


async def test_google_without_a_budget_sends_nothing() -> None:
    google, fake = saved_google()  # the app's own Google, before a tool gives it a budget
    with pytest.raises(NotCountedError):
        await google.text_search("Griffith Observatory", Point(34.05, -118.24))
    with pytest.raises(NotCountedError):
        await google.geocode("Sunset & Vine")
    with pytest.raises(NotCountedError):
        await google.driving_route([Point(*DODGER_STADIUM), Point(*SANTA_MONICA_PIER)])
    assert fake.searched == []


async def test_a_roadside_job_is_priced_even_with_the_routes_used_up() -> None:
    office = Office()
    office.remember(CALL, *DODGER_STADIUM)
    office.set_used(WHOLE_DAY, "routes", PER_DAY["routes"])
    answer = await office.quote(
        reason="Lock-Out", dropoff_address=None, dropoff_lat=None, dropoff_lng=None
    )
    assert answer.price == 65


# ---------------------------------------------------------------- the database's memory


async def test_the_memory_found_spot_matches_what_get_quote_reads() -> None:
    database = D1Database(SqliteD1())
    await database.remember_places(
        CALL, [FoundSpot(34.1, -118.2, True), FoundSpot(34.2, -118.3, False)]
    )
    await database.remember_places(CALL, [FoundSpot(34.1, -118.2, True)])
    assert sorted(await database.found_places(CALL), key=lambda spot: spot.lat) == [
        FoundSpot(34.1, -118.2, True),
        FoundSpot(34.2, -118.3, False),
    ]
    assert await database.found_places(OTHER_CALL) == []


async def test_a_place_found_in_the_area_once_stays_in_the_area() -> None:
    database = D1Database(SqliteD1())
    await database.remember_places(CALL, [FoundSpot(34.1, -118.2, False)])
    await database.remember_places(CALL, [FoundSpot(34.1, -118.2, True)])
    await database.remember_places(CALL, [FoundSpot(34.1, -118.2, False)])
    assert await database.found_places(CALL) == [FoundSpot(34.1, -118.2, True)]


async def test_too_many_places_at_once_is_an_error_never_a_quiet_cut() -> None:
    database = D1Database(SqliteD1())
    spots = [FoundSpot(34.0 + n / 1000, -118.2, True) for n in range(MOST_SPOTS + 1)]
    with pytest.raises(ValueError):
        await database.remember_places(CALL, spots)
    assert await database.found_places(CALL) == []

"""Tests for get_quote and apply_discount.

The drives are real Google Routes answers replayed from google_answers/, and the
database is SQLite in memory running the app's real SQL (sqlite_d1.py).
"""

import asyncio
import time
from datetime import datetime
from typing import Any

import pytest

from saved_google import saved_google
from sqlite_d1 import SqliteD1
from towdemo.database import D1Database
from towdemo.models import (
    ApplyDiscountAnswer,
    ApplyDiscountRequest,
    GetQuoteAnswer,
    GetQuoteRequest,
)
from towdemo.quotes import LOS_ANGELES, Timing, apply_discount, get_quote, say_when

# Lets pytest run the async tests, with anyio (it comes with FastAPI).
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# The same places as google_answers/record.py.
DODGER_STADIUM = {"address": "Dodger Stadium", "lat": 34.073851, "lng": -118.2399583}
SANTA_MONICA_PIER = {"address": "Santa Monica Pier", "lat": 34.0082821, "lng": -118.4987585}
GRIFFITH = {"address": "Griffith Observatory", "lat": 34.1184341, "lng": -118.3003935}
HOLLYWOOD_BLVD = {"address": "6801 Hollywood Boulevard", "lat": 34.1024501, "lng": -118.3399853}
PASADENA = {"address": "Pasadena", "lat": 34.1476527, "lng": -118.144302}

NO_WAITING = Timing(price_seconds=0, question_seconds=0, discount_seconds=0, no_discount_seconds=0)
WEDNESDAY_10_AM = datetime(2026, 12, 2, 10, 0, tzinfo=LOS_ANGELES)
WEDNESDAY_10_PM = datetime(2026, 12, 2, 22, 0, tzinfo=LOS_ANGELES)


def tow(pickup: dict[str, Any] = DODGER_STADIUM, **fields: Any) -> GetQuoteRequest:
    """A complete tow request: a 2015 gray Honda Civic that won't start, from Dodger
    Stadium to Santa Monica Pier. Any field can be changed or removed (set to None)."""
    body: dict[str, Any] = {
        "conversation_id": "conv_test",
        "reason": "Tow",
        "pickup_address": pickup["address"],
        "pickup_lat": pickup["lat"],
        "pickup_lng": pickup["lng"],
        "dropoff_address": SANTA_MONICA_PIER["address"],
        "dropoff_lat": SANTA_MONICA_PIER["lat"],
        "dropoff_lng": SANTA_MONICA_PIER["lng"],
        "vehicle_year": "2015",
        "vehicle_make": "Honda",
        "vehicle_model": "Civic",
        "vehicle_color": "gray",
        "vehicle_issue": "not_starting",
        "goes_into_neutral": "yes",
    }
    body.update(fields)
    return GetQuoteRequest.model_validate({k: v for k, v in body.items() if v is not None})


class Desk:
    """One test's Google, database and clock, with shortcuts for both tools."""

    def __init__(self, now: datetime = WEDNESDAY_10_AM, **google_options: float | int) -> None:
        self.google, self.fake = saved_google(**google_options)
        self.database = D1Database(SqliteD1())
        self.now = now

    async def quote(self, request: GetQuoteRequest, timing: Timing = NO_WAITING) -> GetQuoteAnswer:
        return await get_quote(request, self.google, self.database, timing, self.now)

    async def discount(self, favor: str = "yeah, sure", job: int = 1) -> ApplyDiscountAnswer:
        request = ApplyDiscountRequest(conversation_id="conv_test", favor_answer=favor, job=job)
        return await apply_discount(request, self.database, NO_WAITING)


# ---------------------------------------------------------------- prices


async def test_a_full_tow_gets_its_price_line() -> None:
    desk = Desk()
    answer = await desk.quote(tow())
    # 27,782 meters is 17.3 miles, billed as 18: $95 for the first 5, then 13 at $5.
    assert answer.ok
    assert answer.price == 160
    assert answer.price_cents == 160_00
    assert answer.price_text == "$160"
    assert answer.trip_distance == "about 18 miles"
    assert "Say: \"So it's going to be $160. I can have a driver there in about 30 to 45" in (
        answer.message_for_agent
    )
    assert "Would you like me to get this going for you?" in answer.message_for_agent
    assert "say them in the caller's language" in answer.message_for_agent
    saved = await desk.database.last_quote("conv_test", 1)
    assert saved is not None
    assert saved.price_cents == 160_00


async def test_the_route_goes_through_the_stops() -> None:
    desk = Desk()
    answer = await desk.quote(tow(GRIFFITH, stops=[HOLLYWOOD_BLVD]))
    # 46,776 meters: 30 miles, so $95 + 25 x $5.
    assert answer.price == 220
    assert answer.stops == ["6801 Hollywood Boulevard"]
    assert "and that covers the stop on the way" in answer.message_for_agent
    assert len(desk.fake.route_bodies[0]["intermediates"]) == 1


async def test_storage_at_our_yard_is_in_the_price() -> None:
    desk = Desk()
    request = tow(
        dropoff_address=None,
        dropoff_lat=None,
        dropoff_lng=None,
        dropoff_is_our_yard=True,
        storage_days=2,
    )
    answer = await desk.quote(request)
    # 11,814 meters to the yard: 8 miles, $95 + $15, plus 2 days at $50.
    assert answer.price == 210
    assert answer.dropoff_address == "our yard in Vernon"
    assert "includes 2 days of storage at our yard, at $50 a day" in answer.message_for_agent


async def test_roadside_help_needs_no_route() -> None:
    desk = Desk()
    request = tow(reason="Jump Start", dropoff_address=None, dropoff_lat=None, dropoff_lng=None)
    answer = await desk.quote(request)
    assert answer.price == 65
    assert desk.fake.route_bodies == []


async def test_nights_cost_more() -> None:
    day = await Desk().quote(tow(reason="Lock-Out"))
    night = await Desk(now=WEDNESDAY_10_PM).quote(tow(reason="Lock-Out"))
    assert (day.price, night.price) == (65, 90)


async def test_a_tow_for_later_is_priced_at_that_time_and_says_when() -> None:
    answer = await Desk().quote(tow(scheduled_at="2026-12-05T09:00"))
    assert answer.price == 185  # a Saturday: the night and weekend extra
    assert "We'll have a driver there Saturday, December 5 at 9 AM." in answer.message_for_agent


async def test_a_time_in_the_past_counts_as_now() -> None:
    answer = await Desk().quote(tow(scheduled_at="2026-11-01T09:00"))
    assert answer.price == 160
    assert "in about 30 to 45 minutes" in answer.message_for_agent


def test_times_are_said_like_a_person_would() -> None:
    assert (
        say_when(datetime(2026, 12, 5, 9, 0, tzinfo=LOS_ANGELES)) == "Saturday, December 5 at 9 AM"
    )
    assert say_when(datetime(2026, 12, 7, 14, 30, tzinfo=LOS_ANGELES)) == (
        "Monday, December 7 at 2:30 PM"
    )


# ---------------------------------------------------------------- what's missing


async def test_with_only_a_pickup_it_lists_the_questions_in_order() -> None:
    request = GetQuoteRequest(
        reason="Tow",
        pickup_address="Dodger Stadium",
        pickup_lat=34.073851,
        pickup_lng=-118.2399583,
    )
    answer = await Desk().quote(request)
    assert not answer.ok
    assert answer.price is None
    assert answer.need == "dropoff"
    message = answer.message_for_agent
    assert message.startswith("Don't give a price yet")
    order = [
        "And where are we taking it?",
        "What's the year, make and model",
        "And what color is it?",
        "what's wrong with the vehicle?",
        "Does it go into neutral",
    ]
    assert [message.index(question) for question in order] == sorted(
        message.index(question) for question in order
    )


async def test_without_a_pickup_it_asks_where_the_car_is() -> None:
    request = GetQuoteRequest.model_validate(
        {"reason": "Tow", "pickup_address": "unknown", "pickup_lat": "unknown", "pickup_lng": 0}
    )
    answer = await Desk().quote(request)
    assert answer.need == "pickup"
    assert "Where's the car right now?" in answer.message_for_agent


async def test_a_pickup_said_but_not_looked_up_goes_to_find_place() -> None:
    answer = await Desk().quote(tow(pickup_lat="", pickup_lng=""))
    assert answer.need == "pickup"
    assert "look up the pickup with find_place" in answer.message_for_agent


async def test_a_place_that_did_not_come_from_find_place_is_refused() -> None:
    san_diego = {"address": "Balboa Park", "lat": 32.7341, "lng": -117.1446}
    answer = await Desk().quote(tow(san_diego))
    assert answer.need == "pickup"
    assert "didn't come from find_place" in answer.message_for_agent


async def test_neutral_is_never_asked_for_a_tire_problem_or_a_car_that_drives() -> None:
    flat = await Desk().quote(
        tow(goes_into_neutral=None, vehicle_issue="damaged_tire_or_suspension")
    )
    drives = await Desk().quote(tow(goes_into_neutral=None, vehicle_issue=None, drivable="yes"))
    tesla = await Desk().quote(
        tow(goes_into_neutral=None, vehicle_make="Tesla", vehicle_model="Model 3")
    )
    assert flat.ok and drives.ok and tesla.ok


async def test_a_car_that_will_not_go_into_neutral_needs_dollies() -> None:
    answer = await Desk().quote(tow(goes_into_neutral="no"))
    assert answer.price == 190


async def test_a_flat_tire_needs_to_know_about_the_spare() -> None:
    request = tow(reason="Tire Service", dropoff_address=None, dropoff_lat=None, dropoff_lng=None)
    asked = await Desk().quote(request)
    assert asked.need == "spare"
    priced = await Desk().quote(request.model_copy(update={"has_usable_spare": True}))
    assert priced.price == 75


# ---------------------------------------------------------------- vehicles


async def test_a_pickup_gets_the_size_question_then_its_price() -> None:
    pickup = tow(vehicle_make="Ford", vehicle_model="F-150")
    asked = await Desk().quote(pickup)
    assert asked.need == "weight_class"
    assert asked.vehicle_question
    assert "regular pickup, or a heavier work truck" in asked.message_for_agent

    regular = await Desk().quote(pickup.model_copy(update={"weight_class": 2, "is_loaded": False}))
    loaded = await Desk().quote(pickup.model_copy(update={"weight_class": 2, "is_loaded": True}))
    assert (regular.price, loaded.price) == (185, 210)


async def test_a_heavier_work_truck_goes_to_a_person() -> None:
    answer = await Desk().quote(tow(vehicle_make="Ram", vehicle_model="3500", weight_class=3))
    assert answer.transfer
    assert answer.price is None


async def test_a_van_costs_the_same_as_a_pickup_without_the_question() -> None:
    answer = await Desk().quote(tow(vehicle_make="Ford", vehicle_model="Transit"))
    assert answer.price == 185


@pytest.mark.parametrize("kind", ["rv", "trailer", "container", "offroad"])
async def test_vehicles_we_do_not_tow_are_turned_away_kindly(kind: str) -> None:
    answer = await Desk().quote(tow(vehicle_type=kind, length_ft=30))
    assert answer.decline
    assert answer.price is None
    assert "we only work on cars, SUVs, pickups, vans and motorcycles" in answer.message_for_agent


async def test_a_motorcycle_needs_no_year_make_or_model() -> None:
    request = tow(
        vehicle_type="motorcycle",
        vehicle_year=None,
        vehicle_make=None,
        vehicle_model=None,
        vehicle_said="a Harley",
        vehicle_color="black",
        goes_into_neutral=None,
    )
    answer = await Desk().quote(request)
    assert answer.price == 180


# ---------------------------------------------------------------- crashes


async def test_after_a_crash_insurance_comes_before_the_drop_off() -> None:
    request = tow(reason="Accident", dropoff_address=None, dropoff_lat=None, dropoff_lng=None)
    answer = await Desk().quote(request)
    assert answer.need == "insurance"
    message = answer.message_for_agent
    assert message.index("full coverage") < message.index("where are we taking it")


async def test_with_full_coverage_the_insurance_pays_and_no_price_is_said() -> None:
    request = tow(
        reason="Accident",
        full_coverage=True,
        dropoff_address=None,
        dropoff_lat=None,
        dropoff_lng=None,
    )
    answer = await Desk().quote(request)
    # To the yard: 8 miles, $95 + $15, plus $40 for the crash. Billed to the insurance.
    assert answer.insurance is not None
    assert answer.insurance.customer_pays == 0
    assert answer.insurance.bill_insurance == 150
    assert "nothing for you to pay today" in answer.message_for_agent
    assert "$" not in answer.message_for_agent


async def test_without_full_coverage_a_crash_gets_a_normal_price() -> None:
    answer = await Desk().quote(tow(reason="Accident", full_coverage=False))
    assert answer.price == 200
    assert answer.insurance is None


# ---------------------------------------------------------------- Google trouble


async def test_a_slow_google_gets_an_answer_in_time() -> None:
    desk = Desk(delay_seconds=0.3)
    started = time.monotonic()
    answer = await desk.quote(tow(), Timing(route_seconds=0.1, price_seconds=0))
    assert time.monotonic() - started < 0.25
    assert answer.slow
    assert "Almost there, one more second." in answer.message_for_agent


async def test_google_saying_no_never_crashes_the_call() -> None:
    answer = await Desk(status=403).quote(tow())
    assert answer.lookup_down
    assert answer.price is None


async def test_a_price_takes_a_few_seconds_on_purpose() -> None:
    started = time.monotonic()
    await Desk().quote(tow(), Timing(price_seconds=0.3))
    assert time.monotonic() - started >= 0.3


# ---------------------------------------------------------------- what-if and changes


async def test_a_what_if_price_changes_nothing_about_the_job() -> None:
    desk = Desk()
    await desk.quote(
        tow(
            GRIFFITH,
            dropoff_address="Pasadena",
            dropoff_lat=PASADENA["lat"],
            dropoff_lng=PASADENA["lng"],
        )
    )
    what_if = GetQuoteRequest.model_validate(
        {
            "conversation_id": "conv_test",
            "reason": "Tow",
            "pickup_address": GRIFFITH["address"],
            "pickup_lat": GRIFFITH["lat"],
            "pickup_lng": GRIFFITH["lng"],
            "vehicle_make": "Ford",
            "vehicle_model": "Transit",
            "what_if": True,
        }
    )
    answer = await desk.quote(what_if)
    assert answer.what_if
    assert answer.price == 165  # 14 miles: $140, plus $25 for a van
    assert "Which one are we going with?" in answer.message_for_agent
    saved = await desk.database.last_quote("conv_test", 1)
    assert saved is not None and saved.price_cents == 140_00


async def test_changing_a_booking_is_not_part_of_the_demo() -> None:
    answer = await Desk().quote(tow(change_of="BT-1001"))
    assert answer.need == "change"
    assert "only books new jobs" in answer.message_for_agent


# ---------------------------------------------------------------- apply_discount


async def test_the_discount_asks_for_the_favor_first() -> None:
    desk = Desk()
    await desk.quote(tow())
    answer = await desk.discount(favor="")
    assert answer.need == "favor"
    assert answer.message_for_agent.count("Alright?") == 1
    assert (await desk.database.last_quote("conv_test", 1)).discount_cents is None  # type: ignore[union-attr]


async def test_the_discount_comes_off_the_saved_price() -> None:
    desk = Desk()
    await desk.quote(tow())
    answer = await desk.discount()
    # 10% of $160 is $16.
    assert (answer.first_price, answer.discount_amount, answer.new_price) == (160, 16, 144)
    assert "I was able to take off $16, so that brings it from $160 down to $144." in (
        answer.message_for_agent
    )
    assert answer.message_for_agent.startswith('First say "Hey, you still there?"')


async def test_the_discount_is_given_once_per_call() -> None:
    desk = Desk()
    await desk.quote(tow())
    first = await desk.discount()
    second = await desk.discount(favor="come on, a bit more")
    assert second.new_price == first.new_price == 144
    assert "already discounted once; it can't go lower" in second.message_for_agent


async def test_two_discount_requests_at_once_give_it_only_once() -> None:
    desk = Desk()
    await desk.quote(tow())
    answers = await asyncio.gather(desk.discount(), desk.discount())
    assert [answer.new_price for answer in answers] == [144, 144]
    saved = await desk.database.last_quote("conv_test", 1)
    assert saved is not None and saved.discount_cents == 16_00


async def test_after_the_discount_a_new_price_comes_with_it() -> None:
    desk = Desk()
    await desk.quote(tow())
    await desk.discount()
    answer = await desk.quote(tow(goes_into_neutral="no"))
    # $190, and 10% of it, $19, off.
    assert (answer.price, answer.new_price) == (190, 171)
    assert "So with that it comes out to $190, and with the same discount, $171." in (
        answer.message_for_agent
    )


async def test_no_price_means_nothing_to_discount() -> None:
    answer = await Desk().discount()
    assert answer.need == "quote"
    assert answer.discount_amount is None


async def test_the_discount_hold_takes_its_time() -> None:
    desk = Desk()
    await desk.quote(tow())
    started = time.monotonic()
    request = ApplyDiscountRequest(conversation_id="conv_test", favor_answer="sure")
    await apply_discount(request, desk.database, Timing(discount_seconds=0.3))
    assert time.monotonic() - started >= 0.3


# ---------------------------------------------------------------- the tool settings


def test_only_the_reason_and_the_pickup_are_required() -> None:
    """A new required field would make every price fail until the agent's settings change."""
    required = {name for name, field in GetQuoteRequest.model_fields.items() if field.is_required()}
    assert required == {"reason", "pickup_address", "pickup_lat", "pickup_lng"}
    assert not any(field.is_required() for field in ApplyDiscountRequest.model_fields.values())


def test_numbers_the_agent_does_not_have_yet_count_as_unknown() -> None:
    request = GetQuoteRequest.model_validate(
        {
            "reason": "Tow",
            "pickup_address": "x",
            "pickup_lat": "",
            "pickup_lng": "unknown",
            "weight_class": "2",
            "is_loaded": "false",
            "storage_days": 0,
        }
    )
    assert (request.pickup_lat, request.pickup_lng) == (None, None)
    assert (request.weight_class, request.is_loaded, request.storage_days) == (2, False, None)

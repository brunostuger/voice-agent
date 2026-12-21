"""Tests for the live board: the job cards a visitor sees, and which calls they come from."""

import asyncio
import json
from typing import Any

from sqlite_d1 import SqliteD1
from towdemo import quotes
from towdemo.board import board, job_card
from towdemo.database import BoardRow, D1Database
from towdemo.models import GetQuoteRequest

CALL = "conv_board0000000000000000000001"


def priced(**fields: Any) -> str:
    """A trip as get_quote saves it."""
    trip = {
        "reason": "Tow",
        "pickup_address": "Dodger Stadium",
        "pickup_lat": 34.0612,
        "pickup_lng": -118.22,
        "dropoff_address": "Santa Monica Pier",
        "dropoff_lat": 34.0101,
        "dropoff_lng": -118.4962,
        "vehicle_year": "2015",
        "vehicle_make": "Honda",
        "vehicle_model": "Civic",
        "vehicle_color": "gray",
        **fields,
    }
    return GetQuoteRequest.model_validate(trip).model_dump_json(exclude_none=True)


def row(**fields: Any) -> BoardRow:
    found: dict[str, Any] = {
        "conversation_id": CALL,
        "started_at": "2026-12-07 23:31:00",
        "way": "browser",
        "code": None,
        "job": 1,
        "status": "booked",
        "details": "{}",
        "price_cents": 160_00,
        "discount_cents": None,
        "priced_trip": priced(),
        **fields,
    }
    return BoardRow(**found)


def test_a_booked_tow_shows_what_get_quote_priced() -> None:
    card = job_card(row(details=json.dumps({"pickup_address": "somewhere the agent said"})))
    assert card.status == "booked"
    assert card.service == "Tow"
    assert card.pickup == "Dodger Stadium"
    assert card.dropoff == "Santa Monica Pier"
    assert card.vehicle == "2015 Honda Civic, gray"
    assert (card.price_cents, card.discount_cents, card.you_pay_cents) == (160_00, None, 160_00)
    assert card.insurance_pays is False


def test_the_caller_pays_the_price_minus_the_discount() -> None:
    card = job_card(row(discount_cents=16_00))
    assert (card.price_cents, card.discount_cents, card.you_pay_cents) == (160_00, 16_00, 144_00)


def test_when_insurance_pays_the_caller_pays_nothing() -> None:
    trip = priced(accident=True, full_coverage=True, dropoff_address="")
    # A discount given earlier in the call is carried onto later prices, but here the
    # insurance pays the whole bill, so no discount shows.
    card = job_card(row(priced_trip=trip, price_cents=235_00, discount_cents=23_50))
    assert card.service == "Accident"
    assert card.insurance_pays is True
    assert card.you_pay_cents == 0
    assert card.discount_cents is None
    assert card.price_cents == 235_00
    assert card.dropoff == quotes.YARD_NAME


def test_a_tow_priced_without_a_drop_off_shows_none() -> None:
    card = job_card(row(priced_trip=priced(dropoff_address="", dropoff_lat=None)))
    assert card.dropoff is None


def test_roadside_help_has_no_drop_off() -> None:
    card = job_card(row(priced_trip=priced(reason="Jump Start"), price_cents=65_00))
    assert card.service == "Jump Start"
    assert card.dropoff is None


def test_a_call_back_without_a_price_shows_what_the_agent_saved() -> None:
    saved = {
        "reason": "Tow",
        "pickup_address": "Sunset and Vine",
        "vehicle_make": "Ford",
        "vehicle_model": "F-150",
        "vehicle_color": "unknown",
    }
    card = job_card(
        row(status="callback", details=json.dumps(saved), price_cents=None, priced_trip=None)
    )
    assert card.status == "callback"
    assert (card.service, card.pickup, card.dropoff) == ("Tow", "Sunset and Vine", None)
    assert card.vehicle == "Ford F-150"
    assert (card.price_cents, card.you_pay_cents, card.discount_cents) == (None, None, None)


def test_a_color_corrected_after_the_price_shows_on_the_card() -> None:
    # Speech-to-text heard "white", the price was given, then the caller said "gray".
    trip = priced(vehicle_color="white")
    card = job_card(row(priced_trip=trip, details=json.dumps({"vehicle_color": "gray"})))
    assert card.vehicle == "2015 Honda Civic, gray"
    unknown = job_card(row(priced_trip=trip, details=json.dumps({"vehicle_color": "unknown"})))
    assert unknown.vehicle == "2015 Honda Civic, white"


def test_a_motorcycle_is_named_by_its_make_and_model_then_what_the_caller_said() -> None:
    said_only = priced(
        vehicle_type="motorcycle",
        vehicle_said="scooter",
        vehicle_make="",
        vehicle_model="",
        vehicle_color="red",
    )
    assert job_card(row(priced_trip=said_only)).vehicle == "scooter, red"
    # In a crash call, what the caller said often describes the other car.
    crash = priced(
        vehicle_type="motorcycle",
        vehicle_make="Harley",
        vehicle_model="Sportster",
        vehicle_said="a bus rear-ended me on the 101",
    )
    assert job_card(row(priced_trip=crash)).vehicle == "Harley Sportster, gray"


def test_a_motorcycle_is_a_motorcycle_whatever_the_case() -> None:
    trip = priced(
        vehicle_type="Motorcycle", vehicle_make="Harley", vehicle_model="", vehicle_color=""
    )
    assert job_card(row(priced_trip=trip)).vehicle == "Harley"
    bare = priced(vehicle_type=" motorcycle ", vehicle_make="", vehicle_model="", vehicle_color="")
    assert job_card(row(priced_trip=bare)).vehicle == "motorcycle"


def test_placeholders_never_show_on_a_card() -> None:
    trip = priced(vehicle_year="unknown", vehicle_make="N/A", vehicle_model="", vehicle_color="")
    assert job_card(row(priced_trip=trip)).vehicle is None
    places = job_card(row(priced_trip=priced(pickup_address="unknown", dropoff_address="N/A")))
    assert (places.pickup, places.dropoff) == ("", None)


def test_a_color_alone_is_not_a_vehicle() -> None:
    trip = priced(vehicle_year="", vehicle_make="unknown", vehicle_model="", vehicle_color="gray")
    assert job_card(row(priced_trip=trip)).vehicle is None


def test_saved_text_that_doesnt_read_back_never_breaks_the_board() -> None:
    card = job_card(row(priced_trip="{not json", details="[1, 2]", price_cents=None))
    assert (card.service, card.pickup, card.vehicle) == ("", "", None)
    assert card.you_pay_cents is None


def test_calls_are_grouped_newest_first_with_their_jobs_in_order() -> None:
    newer = "conv_board0000000000000000000002"
    rows = [
        row(conversation_id=newer, started_at="2026-12-08 01:00:00", job=None, status=None),
        row(job=1),
        row(job=2, status="quote", priced_trip=priced(reason="Jump Start"), price_cents=65_00),
    ]
    calls = board(rows)
    assert [call.conversation_id for call in calls] == [newer, CALL]
    assert calls[0].started_at == "2026-12-08T01:00:00Z"
    assert [call.way for call in calls] == ["browser", "browser"]
    assert calls[0].jobs == []
    assert [(job.job, job.status) for job in calls[1].jobs] == [(1, "booked"), (2, "quote")]


# Which calls the board reads (the real SQL, on SQLite)


def add_call(
    sqlite: SqliteD1,
    visitor: str,
    conversation_id: str | None,
    hours_ago: int,
    way: str = "browser",
    code: str | None = None,
) -> None:
    sqlite.connection.execute(
        "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, way, code, day,"
        " month, started_at) VALUES (?, ?, 'address', ?, ?, '2026-12-07', '2026-12',"
        " datetime('now', ?))",
        (conversation_id, visitor, way, code, f"-{hours_ago} hours"),
    )


def add_job(sqlite: SqliteD1, conversation_id: str, job: int) -> None:
    sqlite.connection.execute(
        "INSERT INTO jobs (conversation_id, job, status, details, price_cents)"
        " VALUES (?, ?, 'booked', '{}', 16000)",
        (conversation_id, job),
    )


def test_the_board_reads_only_this_visitors_recent_calls() -> None:
    sqlite = SqliteD1()
    database = D1Database(sqlite)
    add_call(sqlite, "me", "conv_mine0000000000000000000001", hours_ago=30)  # too old
    add_call(sqlite, "me", "conv_mine0000000000000000000002", hours_ago=2)
    add_call(sqlite, "me", None, hours_ago=1)  # no id from ElevenLabs: never on the board
    add_call(sqlite, "someone else", "conv_them0000000000000000000001", hours_ago=1)
    add_call(sqlite, "me", "conv_mine0000000000000000000003", hours_ago=0, way="phone", code="0417")
    add_job(sqlite, "conv_mine0000000000000000000002", 2)
    add_job(sqlite, "conv_mine0000000000000000000002", 1)
    add_job(sqlite, "conv_them0000000000000000000001", 1)

    rows = asyncio.run(database.visitor_calls("me", 24, 10))
    assert [(found.conversation_id, found.job) for found in rows] == [
        ("conv_mine0000000000000000000003", None),
        ("conv_mine0000000000000000000002", 1),
        ("conv_mine0000000000000000000002", 2),
    ]
    assert rows[1].price_cents == 160_00
    assert rows[0].status is None
    # Each row says how its call came in, and a phone call which code started it, so the page
    # can tell that the code it shows was used.
    assert [found.way for found in rows] == ["phone", "browser", "browser"]
    assert [(call.way, call.code) for call in board(rows)] == [("phone", "0417"), ("browser", None)]

    # The limit counts calls, not rows: the second call keeps both its jobs.
    two = asyncio.run(database.visitor_calls("me", 24, 2))
    assert [(found.conversation_id, found.job) for found in two] == [
        ("conv_mine0000000000000000000003", None),
        ("conv_mine0000000000000000000002", 1),
        ("conv_mine0000000000000000000002", 2),
    ]
    newest = asyncio.run(database.visitor_calls("me", 24, 1))
    assert [found.conversation_id for found in newest] == ["conv_mine0000000000000000000003"]

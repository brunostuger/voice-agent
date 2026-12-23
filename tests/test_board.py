"""Tests for the live board: the job cards a visitor sees, and which calls they come from."""

import asyncio
import json
from typing import Any
from urllib.parse import parse_qsl

from sqlite_d1 import SqliteD1
from towdemo import quotes
from towdemo.board import board, find_map, job_card
from towdemo.database import BoardRow, D1Database
from towdemo.models import (
    SCORE_REASONS,
    CallReview,
    GetQuoteRequest,
    JobCard,
    PriceBreakdown,
    PriceLine,
    ScoreReason,
)
from towdemo.numbers import hide_numbers

CALL = "conv_board0000000000000000000001"


def priced(**fields: Any) -> str:
    """A trip as get_quote saves it."""
    trip = {
        "reason": "Tow",
        "pickup_address": "Bluebird Stadium",
        "pickup_lat": 34.0612,
        "pickup_lng": -118.22,
        "dropoff_address": "Pelican Pier",
        "dropoff_lat": 34.0234,
        "dropoff_lng": -118.5012,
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


def plan(*lines: tuple[str, int], meters: int = 0, billed: int = 0, at: str | None = None) -> str:
    """How a price was worked out, as get_quote saves it."""
    found = [PriceLine(label=label, cents=cents) for label, cents in lines]
    return PriceBreakdown(
        meters=meters, billed_miles=billed, lines=found, arrives_at=at
    ).model_dump_json()


STADIUM_TO_PIER = plan(
    ("Tow, first 5 miles included", 95_00),
    ("13 more miles at $5 a mile", 65_00),
    meters=28_500,
    billed=18,
)
"""The $160 tow's breakdown: 28,500 meters shows as 17.8 miles, billed as 18."""


STOP = {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812}


def facts(card: JobCard) -> list[tuple[str, str]]:
    return [(fact.label, fact.text) for fact in card.noted]


def test_a_booked_tow_shows_what_get_quote_priced() -> None:
    card = job_card(row(details=json.dumps({"pickup_address": "somewhere the agent said"})))
    assert card.status == "booked"
    assert card.service == "Tow"
    assert card.pickup == "Bluebird Stadium"
    assert card.dropoff == "Pelican Pier"
    assert card.vehicle == "2015 Honda Civic, gray"
    assert (card.price_cents, card.discount_cents, card.you_pay_cents) == (160_00, None, 160_00)
    assert card.insurance_pays is False


def with_route(breakdown: str) -> str:
    """The same breakdown, with a route line."""
    found = PriceBreakdown.model_validate_json(breakdown)
    return found.model_copy(update={"route": [(34.06, -118.22), (34.02, -118.5)]}).model_dump_json()


def test_a_priced_tow_says_where_its_map_is() -> None:
    card = job_card(row(breakdown=with_route(STADIUM_TO_PIER)))
    assert card.map is not None
    assert card.map.has_route is True
    address, _, query = card.map.url.partition("?")
    assert address == "/voice/api/map"
    asked = dict(parse_qsl(query))
    assert (asked["call"], asked["job"]) == (CALL, "1")
    # A new price for another trip is another address, so the browser gets the new map.
    elsewhere = row(breakdown=with_route(STADIUM_TO_PIER), priced_trip=priced(dropoff_lat=34.05))
    other = job_card(elsewhere).map
    assert other is not None and other.url != card.map.url


def test_roadside_help_has_a_map_without_a_route() -> None:
    found = row(
        priced_trip=priced(reason="Jump Start"),
        price_cents=65_00,
        breakdown=plan(("Jump Start", 65_00)),
    )
    card = job_card(found)
    assert card.map is not None and card.map.has_route is False


def test_a_tow_without_its_route_line_or_a_price_has_no_map() -> None:
    assert job_card(row(breakdown=STADIUM_TO_PIER)).map is None  # priced before maps
    assert job_card(row()).map is None
    assert job_card(row(status="callback", price_cents=None, priced_trip=None)).map is None


def test_a_map_is_found_only_for_a_job_on_the_board() -> None:
    rows = [row(breakdown=with_route(STADIUM_TO_PIER)), row(job=None, conversation_id="conv_other")]
    assert find_map(rows, CALL, 1) is not None
    assert find_map(rows, CALL, 2) is None
    assert find_map(rows, "conv_other", 1) is None
    assert find_map([], CALL, 1) is None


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
        "pickup_address": "Marigold and Fern",
        "vehicle_make": "Ford",
        "vehicle_model": "F-150",
        "vehicle_color": "unknown",
    }
    card = job_card(
        row(status="callback", details=json.dumps(saved), price_cents=None, priced_trip=None)
    )
    assert card.status == "callback"
    assert (card.service, card.pickup, card.dropoff) == ("Tow", "Marigold and Fern", None)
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


# How the price was worked out


def test_a_booked_tow_shows_its_miles_and_how_the_price_was_worked_out() -> None:
    card = job_card(row(breakdown=STADIUM_TO_PIER, priced_trip=priced(stops=[STOP])))
    assert (card.trip_miles, card.billed_miles) == (17.8, 18)
    assert card.stops == ["Poppy and Weston"]  # the miles include the stop
    # A stop with no name stays, so the numbers match the map's pins.
    unnamed = job_card(row(priced_trip=priced(stops=[{**STOP, "address": "unknown"}, STOP])))
    assert unnamed.stops == ["A stop on the way", "Poppy and Weston"]
    assert [(line.label, line.cents) for line in card.price_lines or []] == [
        ("Tow, first 5 miles included", 95_00),
        ("13 more miles at $5 a mile", 65_00),
    ]


def test_a_breakdown_that_doesnt_add_up_to_the_price_never_shows() -> None:
    wrong = job_card(row(breakdown=STADIUM_TO_PIER, price_cents=170_00))
    assert (wrong.price_lines, wrong.trip_miles, wrong.billed_miles) == (None, None, None)
    assert job_card(row(breakdown="{not json")).price_lines is None
    assert job_card(row(breakdown=None)).price_lines is None  # a price from before breakdowns
    assert job_card(row(breakdown=STADIUM_TO_PIER, price_cents=None)).price_lines is None


def test_the_miles_are_rounded_up_and_billed_miles_show_only_when_they_cost_more() -> None:
    # 20,925 meters is 13.0023 miles: shown as 13.1, never as 13.0 "billed as 14".
    card = job_card(
        row(
            breakdown=plan(("Tow", 95_00), ("9 more miles", 45_00), meters=20_925, billed=14),
            price_cents=140_00,
        )
    )
    assert (card.trip_miles, card.billed_miles) == (13.1, 14)
    # A 3.2-mile tow is inside the 5 miles the hook-up includes: its billed miles change nothing.
    short = job_card(
        row(
            breakdown=plan(("Tow, first 5 miles included", 95_00), meters=5_100, billed=4),
            price_cents=95_00,
        )
    )
    assert (short.trip_miles, short.billed_miles) == (3.2, None)
    tiny = job_card(
        row(
            breakdown=plan(("Tow, first 5 miles included", 95_00), meters=60, billed=1),
            price_cents=95_00,
        )
    )
    assert tiny.trip_miles == 0.1  # never 0.0


def test_roadside_help_shows_its_lines_but_no_miles() -> None:
    jump = plan(("Jump Start", 65_00), ("Night or weekend", 25_00))
    card = job_card(row(priced_trip=priced(reason="Jump Start"), price_cents=90_00, breakdown=jump))
    assert (card.trip_miles, card.billed_miles) == (None, None)
    assert [line.label for line in card.price_lines or []] == ["Jump Start", "Night or weekend"]


# Who the customer is and what the dispatcher wrote down


def test_the_card_names_the_customer_with_only_the_last_4_digits() -> None:
    details = {"contact_name": " Pat Example ", "contact_phone_last4": "0147"}
    card = job_card(row(details=json.dumps(details)))
    assert (card.customer, card.phone_last4) == ("Pat Example", "0147")
    odd = {"contact_name": "unknown", "contact_phone_last4": "3105550147"}
    odd_card = job_card(row(details=json.dumps(odd)))
    assert odd_card.customer is None
    assert odd_card.phone_last4 is None  # only ever 4 digits


def test_the_card_says_what_the_dispatcher_wrote_down() -> None:
    details = {
        "vehicle_issue": "not_starting",
        "problem": "The battery light came on",
        "neutral": "yes",
        "drivable": "no",
        "vehicle_spot": "Parking lot",
        "key_location": "under the mat",
        "special_notes": "gate code 1234",
    }
    trip = priced(vehicle_issue="not_starting", goes_into_neutral="yes", drivable="no")
    card = job_card(row(details=json.dumps(details), priced_trip=trip, breakdown=STADIUM_TO_PIER))
    assert facts(card) == [
        ("What's wrong", "Won't start"),
        ("In their words", "The battery light came on"),
        ("Goes into neutral", "Yes"),
        ("Drives", "No"),
        ("Where it's parked", "Parking lot"),
        ("Keys", "under the mat"),
        ("When", "As soon as possible, about 30 to 45 minutes"),
        ("Notes for the driver", "gate code 1234"),
    ]


def test_an_answer_get_quote_priced_wins_over_the_agents_save() -> None:
    card = job_card(
        row(details=json.dumps({"neutral": "no"}), priced_trip=priced(goes_into_neutral="yes"))
    )
    assert facts(card) == [("Goes into neutral", "Yes")]
    winch = job_card(
        row(details=json.dumps({"needs_winching": True}), priced_trip=priced(needs_winching=False))
    )
    assert facts(winch) == []  # get_quote priced it without winching


def test_a_caller_who_doesnt_know_shows_as_not_sure() -> None:
    # get_quote's own question sends "not_sure" for "I don't know".
    card = job_card(row(priced_trip=priced(goes_into_neutral="not_sure")))
    assert facts(card) == [("Goes into neutral", "Not sure")]
    # A priced value the card has no words for gives the agent's save its turn.
    other = job_card(
        row(details=json.dumps({"neutral": "no"}), priced_trip=priced(goes_into_neutral="maybe"))
    )
    assert facts(other) == [("Goes into neutral", "No")]


def test_unknown_answers_never_show_and_neutral_is_only_for_tows() -> None:
    unknown = {"neutral": "unknown", "vehicle_issue": "unknown", "key_location": "N/A"}
    assert facts(job_card(row(details=json.dumps(unknown)))) == []
    jump = job_card(
        row(details=json.dumps({"neutral": "yes"}), priced_trip=priced(reason="Jump Start"))
    )
    assert facts(jump) == []


def test_a_crash_shows_the_insurance_and_another_spot_shows_its_own_words() -> None:
    details = {
        "reason": "Accident",
        "insurance_full_coverage": "unsure",
        "insurance_company": "Example Mutual",
        "vehicle_spot": "Other",
        "vehicle_spot_other": "on the ramp to the 110",
        "private_property": "no",
    }
    card = job_card(row(status="callback", details=json.dumps(details), priced_trip=None))
    assert facts(card) == [
        ("Full coverage", "Not sure"),
        ("Insurance company", "Example Mutual"),
        ("Where it's parked", "on the ramp to the 110"),
    ]
    # Insurance only matters for a crash: a plain tow never shows it.
    plain = job_card(
        row(
            details=json.dumps({"insurance_full_coverage": "no"}),
            priced_trip=priced(full_coverage=False),
        )
    )
    assert facts(plain) == []
    crash = job_card(row(priced_trip=priced(accident=True, full_coverage=False)))
    assert ("Full coverage", "No") in facts(crash)


def test_a_long_number_in_free_text_keeps_only_its_last_4_digits() -> None:
    assert hide_numbers("call my wife at (310) 555-0222 first") == (
        "call my wife at [number ending in 0222] first"
    )
    assert hide_numbers("+1 310 555 0222") == "[number ending in 0222]"
    assert hide_numbers("claim 1234-5678-90") == "claim [number ending in 7890]"
    for written in (
        "310/555/0222",
        "310_555_0222",
        "310\u2013555\u20130222",
        "310\u2011555\u20110222",
    ):
        assert hide_numbers(f"cell {written}") == "cell [number ending in 0222]"
    kept = "2 keys, gate 1234, 500 Home Run Ave, 90000"
    assert hide_numbers(kept) == kept  # short numbers stay
    card = job_card(row(details=json.dumps({"special_notes": "wife: 310.555.0222"})))
    assert facts(card) == [("Notes for the driver", "wife: [number ending in 0222]")]


# The text message and the hand-off


def test_a_booked_job_gets_the_text_message_the_customer_would_get() -> None:
    details = {"contact_name": "Pat Example", "contact_phone_last4": "0147"}
    card = job_card(row(details=json.dumps(details), discount_cents=16_00))
    assert card.text_message is not None
    assert card.text_message.to_last4 == "0147"
    assert card.text_message.text.splitlines() == [
        "BSV Towing: Hi Pat, your tow is booked.",
        "Pickup: Bluebird Stadium",
        "Drop-off: Pelican Pier",
        "Vehicle: 2015 Honda Civic, gray",
        "Total: $144, with your $16 discount",
        "Your driver will be there in about 30 to 45 minutes and calls you on the way.",
    ]


def test_only_a_booked_job_gets_a_text_message() -> None:
    assert job_card(row(status="quote")).text_message is None
    assert job_card(row(status="callback", priced_trip=None, price_cents=None)).text_message is None


def test_the_text_says_when_insurance_pays_and_when_a_later_driver_comes() -> None:
    trip = priced(accident=True, full_coverage=True, dropoff_address="")
    later = plan(
        ("Tow", 195_00), ("Accident", 40_00), meters=8_000, billed=5, at="2026-12-25T09:00:00-08:00"
    )
    card = job_card(
        row(priced_trip=trip, price_cents=235_00, discount_cents=23_00, breakdown=later)
    )
    assert card.text_message is not None
    lines = card.text_message.text.splitlines()
    assert lines[0] == "BSV Towing: Hi, your tow is booked."  # no name was given
    assert "We bill your insurance, so there's nothing for you to pay." in lines
    assert not any(line.startswith("Total") for line in lines)
    assert lines[-1] == "Your driver arrives Friday, December 25 at 9 AM and calls you on the way."
    assert ("When", "Friday, December 25 at 9 AM") in facts(card)
    assert card.text_message.to_last4 is None


def test_nobody_with_the_car_means_the_payment_link_first() -> None:
    card = job_card(row(details=json.dumps({"unattended": "yes"}), breakdown=STADIUM_TO_PIER))
    assert card.text_message is not None
    assert card.text_message.text.splitlines()[-1] == (
        "Our team will call you with the payment link. The driver heads out as soon as it's paid."
    )
    assert ("Nobody with the car", "Yes, paid by link first") in facts(card)


def test_the_text_goes_to_the_other_number_when_the_callers_is_missing() -> None:
    details = {
        "contact_name": "Pat",
        "driver_calls": "other",
        "contact2_name": "Sam",
        "contact2_phone_last4": "2222",
    }
    card = job_card(row(details=json.dumps(details), priced_trip=priced(reason="Lock-Out")))
    assert card.phone_last4 is None
    assert card.text_message is not None and card.text_message.to_last4 == "2222"
    # It goes to Sam, so it greets Sam and says the driver calls them.
    assert card.text_message.text.startswith("BSV Towing: Hi Sam, your lockout service is booked.")
    assert card.text_message.text.endswith("and calls you on the way.")
    assert facts(card) == [("Driver calls", "Sam, phone ending in 2222")]


def test_the_text_to_the_caller_names_the_person_the_driver_calls() -> None:
    details = {
        "contact_name": "Pat",
        "contact_phone_last4": "0147",
        "driver_calls": "other",
        "contact2_name": "Sam",
        "contact2_phone_last4": "2222",
    }
    text = job_card(row(details=json.dumps(details))).text_message
    assert text is not None and text.to_last4 == "0147"
    assert text.text.startswith("BSV Towing: Hi Pat,")
    assert text.text.endswith("and calls Sam on the way.")  # not "calls you"
    nameless = {"contact_phone_last4": "0147", "driver_calls": "other"}
    text = job_card(row(details=json.dumps(nameless))).text_message
    assert text is not None and text.text.endswith("and calls the person you named on the way.")
    both = {"driver_calls": "both", "contact2_name": "Sam", "contact_phone_last4": "0147"}
    text = job_card(row(details=json.dumps(both))).text_message
    assert text is not None and text.text.endswith("and calls you on the way.")


def test_the_greeting_uses_only_a_first_name_that_is_a_word() -> None:
    masked = job_card(row(details=json.dumps({"contact_name": "3105550147"}))).text_message
    assert masked is not None and masked.text.startswith("BSV Towing: Hi, your tow")
    titled = job_card(row(details=json.dumps({"contact_name": "Dr. Pat Example"}))).text_message
    assert titled is not None and titled.text.startswith("BSV Towing: Hi Pat, your tow")


def test_a_long_number_in_a_name_keeps_only_its_last_4_digits() -> None:
    details = {
        "contact_name": "Pat 310-555-0147",
        "driver_calls": "other",
        "contact2_name": "Sam (213) 555-0199",
    }
    card = job_card(row(details=json.dumps(details)))
    assert card.customer == "Pat [number ending in 0147]"
    assert ("Driver calls", "Sam [number ending in 0199]") in facts(card)
    assert card.text_message is not None
    assert "555" not in card.text_message.text


def callback(**saved: object) -> JobCard:
    return job_card(
        row(status="callback", details=json.dumps(saved), priced_trip=None, price_cents=None)
    )


def test_a_job_a_person_finishes_says_why() -> None:
    assert callback(private_property="yes").handoff == (
        "The car is on private property, so a person sets up the tow."
    )
    assert callback(pickup_lat=33.3428, pickup_lng=-118.3278).handoff == (
        "Our tow trucks can't drive out to the island."
    )
    assert callback(stops=[{"address": "Avalon", "lat": 33.3428, "lng": -118.3278}]).handoff == (
        "Our tow trucks can't drive out to the island."
    )
    assert callback(vehicle_make="Freightliner", vehicle_model="M2").handoff == (
        "It's a heavier work truck, which needs our heavy-duty tow truck."
    )
    assert callback(private_property="yes").no_price is None
    assert job_card(row(details=json.dumps({"private_property": "yes"}))).handoff is None


def test_a_job_with_no_price_and_nobody_to_finish_it_promises_no_call() -> None:
    no_price = "No price was given for this job, and the demo calls nobody back."
    plain = callback()
    assert (plain.handoff, plain.no_price) == (None, no_price)
    jump = callback(reason="Jump Start", vehicle_make="Freightliner")  # heavy, but no tow
    assert (jump.handoff, jump.no_price) == (None, no_price)
    rv = callback(vehicle_type="rv", vehicle_make="Winnebago")
    assert (rv.handoff, rv.no_price) == (None, "BSV Towing doesn't work on an RV or motorhome.")
    assert callback(vehicle_type="trailer").no_price == "BSV Towing doesn't work on a trailer."


def test_a_vehicle_we_dont_work_on_is_never_handed_to_a_person() -> None:
    # get_quote turns these away before anything else, so the card never promises a call.
    refused = "BSV Towing doesn't work on an RV or motorhome."
    for saved in (
        {"vehicle_type": "rv", "vehicle_make": "Freightliner"},  # a heavy chassis
        {"vehicle_type": "rv", "private_property": "yes"},
        {"vehicle_type": "rv", "pickup_lat": 33.3428, "pickup_lng": -118.3278},  # the island
    ):
        card = callback(**saved)
        assert (card.handoff, card.no_price) == (None, refused), saved
    assert job_card(row()).no_price is None  # only for jobs with no price


def test_a_change_asked_after_the_booking_shows_on_the_card() -> None:
    assert job_card(row(details=json.dumps({"change_asked": True}))).change_asked is True
    assert (
        job_card(row(status="quote", details=json.dumps({"change_asked": True}))).change_asked
        is False
    )
    assert job_card(row()).change_asked is False


def test_the_board_reads_each_jobs_breakdown() -> None:
    sqlite = SqliteD1()
    add_call(sqlite, "me", CALL, hours_ago=0)
    sqlite.connection.execute(
        "INSERT INTO jobs (conversation_id, job, status, details, price_cents, breakdown)"
        " VALUES (?, 1, 'booked', '{}', 16000, ?)",
        (CALL, STADIUM_TO_PIER),
    )
    [found] = asyncio.run(D1Database(sqlite).visitor_calls("me", 24, 10))
    assert found.breakdown == STADIUM_TO_PIER
    assert board([found])[0].jobs[0].trip_miles == 17.8


# The review after the call


REASONS = [
    ScoreReason(points=10, text="Booked the job"),
    ScoreReason(points=-1, text="Pushed back a little on the price", quote="any <b>better</b>?"),
]


def add_review(sqlite: SqliteD1, **fields: Any) -> None:
    review: dict[str, Any] = {
        "conversation_id": CALL,
        "finished_at": "2026-12-07 23:33:00",
        "outcome": "booked",
        "score": 9,
        "reasons": SCORE_REASONS.dump_json(REASONS).decode(),
        "seconds": 106,
        "cost_cents": 40,
        **fields,
    }
    sqlite.connection.execute(
        f"INSERT INTO call_reviews ({', '.join(review)}) VALUES (:{', :'.join(review)})", review
    )


def reviewed(**fields: Any) -> CallReview | None:
    """The review on the board of a call with two jobs."""
    sqlite = SqliteD1()
    add_call(sqlite, "me", CALL, hours_ago=0)
    add_job(sqlite, CALL, 1)
    add_job(sqlite, CALL, 2)
    add_review(sqlite, **fields)
    [call] = board(asyncio.run(D1Database(sqlite).visitor_calls("me", 24, 10)))
    assert len(call.jobs) == 2  # the review never doubles the jobs
    return call.review


def test_a_finished_call_shows_its_score_with_the_reasons() -> None:
    assert reviewed() == CallReview(score=9, reasons=REASONS, seconds=106, cost_cents=40)


def test_a_call_with_no_finished_review_shows_none_yet() -> None:
    assert reviewed(finished_at=None, outcome=None, score=None) is None
    # The calls from before reviews were added have a finished one with nothing in it.
    empty = dict.fromkeys(("outcome", "score", "reasons", "seconds", "cost_cents"))
    assert reviewed(**empty) is None


def test_a_call_with_no_score_says_why() -> None:
    silent = reviewed(outcome="silent", score=None, reasons="[]")
    assert silent is not None and silent.score is None
    assert silent.no_score == "Nobody said anything on this call, so there's nothing to score."
    changed = reviewed(outcome="changed", score=None, reasons="[]", cost_cents=None)
    assert changed is not None and "aren't the demo's" in (changed.no_score or "")
    assert changed.cost_cents is None
    unknown = reviewed(outcome="something new", score=None, reasons="[]")
    assert unknown is not None and unknown.no_score == "This call has no score."


def test_reasons_that_dont_read_back_never_break_the_board() -> None:
    for odd in ("not JSON", "{}", '[{"points": "many"}]', None):
        found = reviewed(reasons=odd)
        assert found is not None and (found.score, found.reasons) == (9, [])

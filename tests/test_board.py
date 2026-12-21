"""Tests for the live board: the job cards a visitor sees, and which calls they come from."""

import asyncio
import json
from typing import Any

from sqlite_d1 import SqliteD1
from towdemo import quotes
from towdemo.board import board, hide_numbers, job_card
from towdemo.database import BoardRow, D1Database
from towdemo.models import GetQuoteRequest, JobCard, PriceBreakdown, PriceLine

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


def plan(*lines: tuple[str, int], meters: int = 0, billed: int = 0, at: str | None = None) -> str:
    """How a price was worked out, as get_quote saves it."""
    found = [PriceLine(label=label, cents=cents) for label, cents in lines]
    return PriceBreakdown(
        meters=meters, billed_miles=billed, lines=found, arrives_at=at
    ).model_dump_json()


DODGER_TO_PIER = plan(
    ("Tow, first 5 miles included", 95_00),
    ("13 more miles at $5 a mile", 65_00),
    meters=28_500,
    billed=18,
)
"""The $160 tow's breakdown: 28,500 meters is 17.8 miles, billed as 18."""


def facts(card: JobCard) -> list[tuple[str, str]]:
    return [(fact.label, fact.text) for fact in card.noted]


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


# How the price was worked out


def test_a_booked_tow_shows_its_miles_and_how_the_price_was_worked_out() -> None:
    card = job_card(row(breakdown=DODGER_TO_PIER))
    assert (card.trip_miles, card.billed_miles) == (17.8, 18)
    assert [(line.label, line.cents) for line in card.price_lines or []] == [
        ("Tow, first 5 miles included", 95_00),
        ("13 more miles at $5 a mile", 65_00),
    ]


def test_a_breakdown_that_doesnt_add_up_to_the_price_never_shows() -> None:
    wrong = job_card(row(breakdown=DODGER_TO_PIER, price_cents=170_00))
    assert (wrong.price_lines, wrong.trip_miles, wrong.billed_miles) == (None, None, None)
    assert job_card(row(breakdown="{not json")).price_lines is None
    assert job_card(row(breakdown=None)).price_lines is None  # a price from before breakdowns
    assert job_card(row(breakdown=DODGER_TO_PIER, price_cents=None)).price_lines is None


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
    card = job_card(row(details=json.dumps(details), priced_trip=trip, breakdown=DODGER_TO_PIER))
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


def test_unknown_answers_never_show_and_neutral_is_only_for_tows() -> None:
    unknown = {"neutral": "unknown", "vehicle_issue": "unknown", "key_location": "N/A"}
    assert facts(job_card(row(details=json.dumps(unknown)))) == []
    jump = job_card(
        row(details=json.dumps({"neutral": "yes"}), priced_trip=priced(reason="Jump Start"))
    )
    assert facts(jump) == []


def test_a_crash_shows_the_insurance_and_another_spot_shows_its_own_words() -> None:
    details = {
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


def test_a_long_number_in_free_text_keeps_only_its_last_4_digits() -> None:
    assert hide_numbers("call my wife at (310) 555-0222 first") == (
        "call my wife at [number ending in 0222] first"
    )
    assert hide_numbers("+1 310 555 0222") == "[number ending in 0222]"
    assert hide_numbers("claim 1234-5678-90") == "claim [number ending in 7890]"
    kept = "2 keys, gate 1234, 500 Home Run Ave, 90012"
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
        "Pickup: Dodger Stadium",
        "Drop-off: Santa Monica Pier",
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
    card = job_card(row(details=json.dumps({"unattended": "yes"}), breakdown=DODGER_TO_PIER))
    assert card.text_message is not None
    assert card.text_message.text.splitlines()[-1] == (
        "Our team will call you with the payment link. The driver heads out as soon as it's paid."
    )
    assert ("Nobody with the car", "Yes, paid by link first") in facts(card)


def test_the_text_goes_to_the_other_number_when_the_callers_is_missing() -> None:
    details = {"driver_calls": "other", "contact2_name": "Sam", "contact2_phone_last4": "2222"}
    card = job_card(row(details=json.dumps(details), priced_trip=priced(reason="Lock-Out")))
    assert card.phone_last4 is None
    assert card.text_message is not None and card.text_message.to_last4 == "2222"
    assert "your lockout service is booked" in card.text_message.text
    assert card.text_message.text.endswith("and calls Sam on the way.")  # not "calls you"
    assert facts(card) == [("Driver calls", "Sam, phone ending in 2222")]
    nameless = {"driver_calls": "other", "contact2_phone_last4": "2222"}
    text = job_card(row(details=json.dumps(nameless))).text_message
    assert text is not None and text.text.endswith("and calls the person you named on the way.")
    both = {"driver_calls": "both", "contact2_name": "Sam", "contact_phone_last4": "0147"}
    text = job_card(row(details=json.dumps(both))).text_message
    assert text is not None and text.text.endswith("and calls you on the way.")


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
    assert callback(reason="Jump Start", vehicle_make="Freightliner").handoff == (
        "No price was given for this job in the call."
    )
    assert callback().handoff == "No price was given for this job in the call."
    assert job_card(row(details=json.dumps({"private_property": "yes"}))).handoff is None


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
        (CALL, DODGER_TO_PIER),
    )
    [found] = asyncio.run(D1Database(sqlite).visitor_calls("me", 24, 10))
    assert found.breakdown == DODGER_TO_PIER
    assert board([found])[0].jobs[0].trip_miles == 17.8

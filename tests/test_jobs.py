"""Tests for save_call_details (jobs.py) and caller_asked_to_wait (hold.py).

The database is SQLite in memory running the app's real SQL (sqlite_d1.py), on the
tables made by migrations/.
"""

import asyncio
import json
import time
from typing import Any

import pytest

from sqlite_d1 import SqliteD1
from towdemo.database import D1Database, SavedJob
from towdemo.hold import caller_asked_to_wait
from towdemo.jobs import (
    NOT_SAVED_FIELDS,
    SEE_YOU,
    TAKE_CARE,
    TALK_SOON,
    Timing,
    save_call_details,
)
from towdemo.models import HoldRequest, SaveDetailsAnswer, SaveDetailsRequest
from towdemo.numbers import SAVED_AS_SAID
from towdemo.quotes import CALL_BACK_GOODBYE, IN_THEIR_LANGUAGE

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


NO_WAITING = Timing(booking_seconds=0, other_seconds=0, problem_seconds=0)
CALL = "conv_test123"
ALL_SET = "you're all set"


def booking(**fields: Any) -> SaveDetailsRequest:
    """A full booking, the way the agent sends it after the caller's yes, phone and name.
    Any field can be changed or removed (set to None)."""
    body: dict[str, Any] = {
        "conversation_id": CALL,
        "caller_phone": "+13105550147",
        "caller_intent": "book",
        "reason": "Tow",
        "contact_name": "Pat Example",
        "contact_phone": "(310) 555-0147",
        "pickup_address": "Bluebird Stadium",
        "pickup_lat": 34.0612345,
        "pickup_lng": -118.2212345,
        "dropoff_address": "Pelican Pier",
        "dropoff_lat": 34.0234567,
        "dropoff_lng": -118.5012345,
        "vehicle_year": "2015",
        "vehicle_make": "Honda",
        "vehicle_model": "Civic",
        "vehicle_color": "gray",
        "vehicle_issue": "not_starting",
        "neutral": "yes",
        "special_notes": "keys with the caller",
    }
    body.update(fields)
    return SaveDetailsRequest.model_validate({k: v for k, v in body.items() if v is not None})


async def priced(database: D1Database, job: int = 1, cents: int = 16000, **trip: Any) -> None:
    """get_quote gave this job a price in this call, for the trip in `trip` (what get_quote
    was asked; nothing means any trip matches), saved with how it was worked out."""
    await database.save_quote(CALL, job, json.dumps(trip), cents, 1600, breakdown_for(cents))


def breakdown_for(cents: int) -> str:
    """A saved price's breakdown: one line, so it adds up to the price."""
    return json.dumps(
        {"meters": 28_500, "billed_miles": 18, "lines": [{"label": "Tow", "cents": cents}]}
    )


async def save(database: D1Database, request: SaveDetailsRequest) -> SaveDetailsAnswer:
    return await save_call_details(request, database, NO_WAITING)


def rows(fake: SqliteD1) -> list[dict[str, Any]]:
    return [dict(row) for row in fake.connection.execute("SELECT * FROM jobs ORDER BY job")]


def saved_details(fake: SqliteD1, job: int = 1) -> dict[str, Any]:
    row = fake.connection.execute("SELECT details FROM jobs WHERE job = ?", (job,)).fetchone()
    return dict(json.loads(row["details"]))


@pytest.fixture
def fake() -> SqliteD1:
    return SqliteD1()


@pytest.fixture
def database(fake: SqliteD1) -> D1Database:
    return D1Database(fake)


# ---------------------------------------------------------------- a booking


async def test_a_yes_with_a_price_is_booked_and_gets_the_close(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, booking())
    assert answer.ok and answer.saved and answer.status == "booked"
    assert ALL_SET in answer.message_for_agent
    assert SEE_YOU in answer.message_for_agent
    assert "Never say the all-set line twice" in answer.message_for_agent
    # "That's it. How long will he be?" once got a goodbye instead of an answer.
    assert "Any other question, even right after" in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "booked"
    assert row["saves"] == 1


async def test_the_price_comes_from_get_quote_never_from_the_agent(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, cents=16000)
    await database.give_discount(CALL, 1, 16000, 1600)
    # Even if the agent sent a price of its own, there's no field for it: it's ignored.
    await save(database, SaveDetailsRequest.model_validate({**booking().model_dump(), "price": 1}))
    [row] = rows(fake)
    assert row["price_cents"] == 16000
    assert row["discount_cents"] == 1600


async def test_a_yes_without_a_price_is_never_booked(fake: SqliteD1, database: D1Database) -> None:
    answer = await save(database, booking())
    assert not answer.ok
    assert answer.saved and answer.status == "callback"
    assert answer.need == "quote"
    assert "Not booked" in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent
    assert TALK_SOON in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "callback"
    assert row["price_cents"] is None


async def test_a_price_for_another_job_does_not_book_this_one(database: D1Database) -> None:
    await priced(database, job=2)
    answer = await save(database, booking())
    assert answer.status == "callback"


async def test_once_priced_the_same_yes_books_it(fake: SqliteD1, database: D1Database) -> None:
    await save(database, booking())
    await priced(database)
    answer = await save(database, booking())
    assert answer.status == "booked"
    assert ALL_SET in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "booked"
    assert row["price_cents"] == 16000


# ---------------------------------------------------------------- a number the driver can call


def browser_booking(**fields: Any) -> SaveDetailsRequest:
    """A booking from a browser call: no number it's calling from, and none said yet."""
    return booking(**{"caller_phone": "", "contact_phone": None, **fields})


async def test_a_browser_call_with_no_number_is_not_booked_and_asks_for_one(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, browser_booking())
    assert not answer.ok and answer.saved
    assert answer.status == "quote" and answer.need == "phone"
    assert "What's the best number to reach you?" in answer.message_for_agent
    assert "never ask whether the number they're calling from" in answer.message_for_agent
    assert "never tell them it's booked" in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent
    assert "in contact_phone" in answer.message_for_agent
    # If they won't give one: any made-up number works on the demo line, and no promise to
    # call back "at this number", there isn't one.
    assert "This is a demo line, so a made-up number works too." in answer.message_for_agent
    assert "The driver needs a number to call" in answer.message_for_agent
    assert TAKE_CARE in answer.message_for_agent
    assert "this number" not in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "quote"
    assert row["price_cents"] == 16000  # the price stays with the job


@pytest.mark.parametrize(
    "said",
    [
        "310-555-0147 ext 22",
        "(310) 555-0147, extension 22",
        "3105550147x22",
        "310.555.0147 Ext. 22",
        "310 555 0147 #22",
    ],
)
async def test_an_extension_is_cut_off_so_the_last_4_digits_are_right(
    said: str, fake: SqliteD1, database: D1Database
) -> None:
    assert SaveDetailsRequest(contact_phone=said).contact_phone == "3105550147"
    await priced(database)
    await save(database, booking(contact_phone=said))
    assert saved_details(fake)["contact_phone_last4"] == "0147"  # not "4722"


def test_a_number_without_an_extension_keeps_every_digit() -> None:
    assert SaveDetailsRequest(contact_phone="+1 (310) 555-0147").contact_phone == "13105550147"
    assert SaveDetailsRequest(contact_phone="#3105550147").contact_phone == "3105550147"


async def test_the_number_they_give_next_books_it(fake: SqliteD1, database: D1Database) -> None:
    await priced(database)
    await save(database, browser_booking())
    answer = await save(database, browser_booking(contact_phone="310 555 0147"))
    assert answer.status == "booked"
    assert ALL_SET in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "booked"
    assert saved_details(fake)["contact_phone_last4"] == "0147"


async def test_a_number_given_in_an_earlier_save_counts(
    fake: SqliteD1, database: D1Database
) -> None:
    await save(database, browser_booking(caller_intent="other", contact_phone="3105550147"))
    await priced(database)
    answer = await save(database, browser_booking())
    assert answer.status == "booked"


async def test_the_other_contacts_number_counts_too(database: D1Database) -> None:
    # The agent put a typed number in contact2_phone in a test chat.
    await priced(database)
    answer = await save(database, browser_booking(contact2_phone="213-555-0199"))
    assert answer.status == "booked"


@pytest.mark.parametrize(
    ("number", "digits"), [("555-0147", "7 digits"), ("0147", "4 digits"), ("7", "1 digit,")]
)
@pytest.mark.parametrize("field", ["contact_phone", "contact2_phone"])
async def test_a_number_without_its_area_code_is_asked_for_again(
    number: str, digits: str, field: str, fake: SqliteD1, database: D1Database
) -> None:
    # Visitors are told to use a made-up number, and many will say "555-0147".
    await priced(database)
    answer = await save(database, browser_booking(**{field: number}))
    assert answer.need == "phone"
    assert f"has only {digits}" in answer.message_for_agent
    assert "Could I get the whole number again, with the area code?" in answer.message_for_agent
    assert f"in {field}." in answer.message_for_agent
    assert "best number to reach you" not in answer.message_for_agent
    assert f"{field}_last4" not in saved_details(fake)


@pytest.mark.parametrize("words", ["unknown", "the one I'm calling from"])
async def test_words_instead_of_a_number_get_the_number_question(
    words: str, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, browser_booking(contact_phone=words))
    assert answer.need == "phone"
    assert "What's the best number to reach you?" in answer.message_for_agent


async def test_a_number_said_without_its_area_code_on_a_phone_call_is_asked_again(
    fake: SqliteD1, database: D1Database
) -> None:
    # Never booked under the number they call from: they said they wanted another one.
    await priced(database)
    answer = await save(database, booking(contact_phone="555-0199", caller_phone="+13105550147"))
    assert answer.need == "phone"
    assert "Could I get the whole number again, with the area code?" in answer.message_for_agent
    assert "calling from" not in answer.message_for_agent
    assert "contact_phone_last4" not in saved_details(fake)
    answer = await save(database, booking(contact_phone="2135550199", caller_phone="+13105550147"))
    assert answer.status == "booked"
    assert saved_details(fake)["contact_phone_last4"] == "0199"


async def test_a_short_other_number_on_a_phone_call_is_asked_again(database: D1Database) -> None:
    # The agent's steps put the number they call from in contact_phone and the other in
    # contact2_phone: "No, use 555-0199" must not book under the number they call from.
    await priced(database)
    answer = await save(
        database,
        booking(
            contact_phone="+13105550147", contact2_phone="555-0199", caller_phone="+13105550147"
        ),
    )
    assert answer.need == "phone"
    assert "in contact2_phone." in answer.message_for_agent


async def test_a_short_number_after_the_booking_is_asked_for_again(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    late = SaveDetailsRequest(
        conversation_id=CALL, contact2_phone="555-0199", key_location="under the mat"
    )
    answer = await save(database, late)
    assert answer.status == "booked"
    assert "The rest is saved, but not the number." in answer.message_for_agent
    assert 'caller_intent "other"' in answer.message_for_agent
    assert SEE_YOU in answer.message_for_agent  # if they'd rather not
    assert "Could I get the whole number again, with the area code?" in answer.message_for_agent
    assert "in contact2_phone." in answer.message_for_agent
    details = saved_details(fake)
    assert details["key_location"] == "under the mat"
    assert "contact2_phone_last4" not in details
    assert rows(fake)[0]["status"] == "booked"


async def test_a_corrected_number_right_after_the_booking_gets_no_second_close(
    fake: SqliteD1, database: D1Database
) -> None:
    # Fixing a short number takes only seconds, and the agent may send the whole booking
    # again: that's a correction, not the booking's answer getting lost.
    await priced(database)
    await save(database, booking())
    fake.connection.execute("UPDATE jobs SET updated_at = datetime('now', '-40 seconds')")
    await save(database, SaveDetailsRequest(conversation_id=CALL, contact2_phone="555-0199"))
    answer = await save(database, booking(contact2_phone="213-555-0199"))
    assert ALL_SET not in answer.message_for_agent
    assert "It's added to the booking." in answer.message_for_agent
    assert saved_details(fake)["contact2_phone_last4"] == "0199"


async def test_when_the_driver_calls_someone_else_it_needs_their_number(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    for_mom = {"for_someone_else": True, "driver_calls": "other", "contact2_name": "Mom"}
    answer = await save(database, booking(**for_mom))
    assert answer.need == "phone"
    assert "best number to reach them?" in answer.message_for_agent
    assert "in contact2_phone." in answer.message_for_agent
    answer = await save(database, booking(**for_mom, contact2_phone="2135550199"))
    assert answer.status == "booked"


async def test_when_the_driver_calls_someone_else_only_their_number_must_be_whole(
    database: D1Database,
) -> None:
    await priced(database)
    for_mom = {"for_someone_else": True, "driver_calls": "other", "contact2_phone": "2135550199"}
    # The caller's own number was cut short, but the driver calls mom, and hers is whole.
    answer = await save(database, browser_booking(**for_mom, contact_phone="555-0147"))
    assert answer.status == "booked"


async def test_a_hidden_caller_id_is_not_a_number(database: D1Database) -> None:
    # Twilio sends a hidden caller as digits that aren't a whole number.
    await priced(database)
    answer = await save(database, booking(contact_phone=None, caller_phone="+266696687"))
    assert answer.need == "phone"
    assert "What's the best number to reach you?" in answer.message_for_agent


async def test_no_number_yet_waits_like_a_booking(database: D1Database) -> None:
    # The agent said "One moment while I get this saved": the answer comes after that line.
    await priced(database)
    timing = Timing(booking_seconds=0.3, other_seconds=0, problem_seconds=0)
    started = time.monotonic()
    answer = await save_call_details(browser_booking(), database, timing)
    assert answer.need == "phone"
    assert time.monotonic() - started >= 0.3


async def test_a_phone_call_with_no_number_said_books_with_the_number_it_comes_from(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, booking(contact_phone=None, caller_phone="+13105550147"))
    assert answer.status == "booked"
    assert saved_details(fake)["contact_phone_last4"] == "0147"


async def test_a_second_job_uses_the_number_given_for_the_first(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await priced(database, job=2, cents=6500)
    await save(database, browser_booking(contact_phone="3105550147"))
    second = browser_booking(job=2, reason="Jump Start", dropoff_address=None)
    answer = await save(database, second)
    assert answer.status == "booked"
    assert [row["status"] for row in rows(fake)] == ["booked", "booked"]
    # The second job's card has the number too, for its text message.
    assert saved_details(fake, 2)["contact_phone_last4"] == "0147"


async def test_a_third_job_uses_the_newest_number(fake: SqliteD1, database: D1Database) -> None:
    for job, cents in ((1, 16000), (2, 6500), (3, 6500)):
        await priced(database, job=job, cents=cents)
    await save(database, browser_booking(contact_phone="3105550147"))
    jump = {"reason": "Jump Start", "dropoff_address": None}
    await save(database, browser_booking(job=2, contact_phone="2135550199", **jump))
    await save(database, browser_booking(job=3, **jump))
    assert saved_details(fake, 3)["contact_phone_last4"] == "0199"


async def test_a_second_job_with_no_number_anywhere_asks_for_one(database: D1Database) -> None:
    await priced(database, job=2, cents=6500)
    answer = await save(database, browser_booking(job=2, reason="Jump Start", dropoff_address=None))
    assert answer.need == "phone"


async def test_the_other_persons_number_from_the_first_job_isnt_the_callers(
    database: D1Database,
) -> None:
    # Job 1 was mom's car: her number is no way to reach the caller about job 2.
    await priced(database)
    await priced(database, job=2, cents=6500)
    await save(database, browser_booking(driver_calls="other", contact2_phone="2135550199"))
    second = browser_booking(job=2, reason="Jump Start", dropoff_address=None)
    answer = await save(database, second)
    assert answer.need == "phone"


# ---------------------------------------------------------------- saved once, never twice


async def test_the_same_booking_twice_is_one_job_and_gets_the_same_close(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    first = await save(database, booking())
    again = await save(database, booking())
    assert again.message_for_agent == first.message_for_agent
    [row] = rows(fake)
    assert row["saves"] == 2


async def test_two_saves_arriving_together_keep_both_details(
    fake: SqliteD1, database: D1Database
) -> None:
    # Before any price, so neither save is a booking and both are merged.
    await asyncio.gather(
        save(database, booking(caller_intent="other", special_notes=None)),
        save(database, booking(caller_intent="other", vehicle_color=None, key_location="mat")),
    )
    [row] = rows(fake)
    assert row["saves"] == 2
    details = saved_details(fake)
    assert details["vehicle_color"] == "gray"
    assert details["key_location"] == "mat"


async def test_two_later_saves_arriving_together_keep_both_details(
    fake: SqliteD1, database: D1Database
) -> None:
    await save(database, booking(caller_intent="other"))
    # Both read the job after its first save, then both try to write it.
    await asyncio.gather(
        save(database, SaveDetailsRequest(conversation_id=CALL, vehicle_spot="Street")),
        save(database, SaveDetailsRequest(conversation_id=CALL, key_location="under the mat")),
    )
    [row] = rows(fake)
    assert row["saves"] == 3
    details = saved_details(fake)
    assert details["vehicle_spot"] == "Street"
    assert details["key_location"] == "under the mat"


async def test_a_job_that_keeps_changing_gets_the_try_again_answer() -> None:
    class AlwaysChanged(D1Database):
        async def save_job(self, *args: Any, **kwargs: Any) -> bool:
            return False

    answer = await save(AlwaysChanged(SqliteD1()), booking())
    assert not answer.ok and not answer.saved
    assert answer.need == "retry"


# ---------------------------------------------------------------- the trip that was priced

STADIUM_TO_PIER: dict[str, Any] = {
    "reason": "Tow",
    "pickup_lat": 34.0612345,
    "pickup_lng": -118.2212345,
    "dropoff_lat": 34.0234567,
    "dropoff_lng": -118.5012345,
}


async def test_a_yes_for_the_trip_that_was_priced_is_booked(database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    answer = await save(database, booking(dropoff_lat=34.0234))  # a few meters off: same place
    assert answer.status == "booked"


async def test_a_yes_for_another_drop_off_than_the_priced_one_is_not_booked(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    tulip_bowl = {"dropoff_address": "Tulip Bowl", "dropoff_lat": 34.19, "dropoff_lng": -118.15}
    answer = await save(database, booking(**tulip_bowl))
    assert not answer.ok and answer.saved
    assert answer.need == "requote"
    assert ALL_SET not in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "callback"
    assert row["price_cents"] is None  # the $160 was for the pier, not the Tulip Bowl


async def test_a_yes_for_another_roadside_service_than_the_priced_one_is_not_booked(
    database: D1Database,
) -> None:
    await priced(database, reason="Jump Start", pickup_lat=34.0612345, pickup_lng=-118.2212345)
    answer = await save(database, booking(reason="Lock-Out", dropoff_address=None))
    assert answer.need == "requote"


async def test_a_crash_tow_priced_as_a_tow_is_the_same_service(database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    answer = await save(database, booking(reason="Accident"))
    assert answer.status == "booked"


async def test_after_a_new_price_for_the_new_trip_the_yes_books_it(database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    tulip_bowl: dict[str, Any] = {"dropoff_lat": 34.19, "dropoff_lng": -118.15}
    await save(database, booking(**tulip_bowl))
    await priced(database, cents=13500, **{**STADIUM_TO_PIER, **tulip_bowl})
    answer = await save(database, booking(**tulip_bowl))
    assert answer.status == "booked"


async def test_an_unknown_address_keeps_the_places_map_point(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking(caller_intent="other"))
    answer = await save(database, booking(pickup_address="unknown", pickup_lat=None))
    assert answer.status == "booked"
    details = saved_details(fake)
    assert details["pickup_address"] == "Bluebird Stadium"
    assert details["pickup_lat"] == 34.0612345


async def test_a_place_without_a_map_point_is_compared_by_its_address(
    database: D1Database,
) -> None:
    await priced(database, **STADIUM_TO_PIER, dropoff_address="Pelican Pier")
    no_points = {"dropoff_lat": None, "dropoff_lng": None}
    answer = await save(database, booking(**no_points, dropoff_address="Tulip Bowl"))
    assert answer.need == "requote"
    assert "latitude and longitude" in answer.message_for_agent
    answer = await save(database, booking(**no_points, dropoff_address="pelican pier."))
    assert answer.status == "booked"


async def test_a_new_address_drops_the_old_places_map_point(
    fake: SqliteD1, database: D1Database
) -> None:
    # The pier was saved with its point, then the price was redone for the Tulip Bowl.
    await save(database, booking(caller_intent="quote"))
    tulip_bowl = {"dropoff_address": "Tulip Bowl", "dropoff_lat": 34.19, "dropoff_lng": -118.15}
    await priced(database, **{**STADIUM_TO_PIER, **tulip_bowl})
    # The yes names the Tulip Bowl but sends no point: the pier's point must not stay.
    answer = await save(database, booking(dropoff_address="Tulip Bowl", dropoff_lat=None))
    assert answer.status == "booked"
    assert "dropoff_lat" not in saved_details(fake)


async def test_a_stop_added_after_the_price_is_not_booked(database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    stop = {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812}
    answer = await save(database, booking(stops=[stop]))
    assert answer.need == "requote"


async def test_the_booked_job_keeps_a_copy_of_what_was_priced(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    [row] = rows(fake)
    assert json.loads(row["priced_trip"]) == STADIUM_TO_PIER
    assert row["breakdown"] == breakdown_for(16000)  # how the price was worked out, too


async def test_a_new_price_after_the_booking_never_changes_the_booked_breakdown(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    await priced(database, cents=22000, **STADIUM_TO_PIER)
    await save(database, booking(caller_intent="other", special_notes="gate code 1234"))
    [row] = rows(fake)
    assert (row["price_cents"], row["breakdown"]) == (16000, breakdown_for(16000))


# ---------------------------------------------------------------- a booked job is frozen


async def test_a_change_after_the_booking_never_changes_the_booked_trip(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    change = SaveDetailsRequest.model_validate(
        {
            "conversation_id": CALL,
            "change_asked": True,
            "special_notes": "wants the Tulip Bowl",
            "dropoff_address": "Tulip Bowl",
            "dropoff_lat": 34.19,
            "dropoff_lng": -118.15,
        }
    )
    answer = await save(database, change)
    assert "office will call you right back" in answer.message_for_agent
    [row] = rows(fake)
    details = saved_details(fake)
    assert details["dropoff_address"] == "Pelican Pier"
    assert details["change_asked"] is True
    assert details["special_notes"] == "keys with the caller; wants the Tulip Bowl"
    assert row["price_cents"] == 16000


async def test_a_new_price_after_the_booking_never_changes_the_booked_price(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    await priced(database, cents=99000, **STADIUM_TO_PIER)  # get_quote asked again later
    await save(database, SaveDetailsRequest(conversation_id=CALL, special_notes="gate 12"))
    assert rows(fake)[0]["price_cents"] == 16000


async def test_another_trip_saved_as_the_booked_job_changes_nothing(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    # A second job (a jump start somewhere else), sent without job 2.
    answer = await save(
        database,
        booking(
            reason="Jump Start",
            pickup_address="Owl Hill Observatory",
            pickup_lat=34.1434567,
            pickup_lng=-118.2812345,
            dropoff_address=None,
            dropoff_lat=None,
            dropoff_lng=None,
        ),
    )
    assert not answer.ok and not answer.saved
    assert answer.need == "job2"
    assert ALL_SET not in answer.message_for_agent
    [row] = rows(fake)
    assert row["saves"] == 1
    assert saved_details(fake)["reason"] == "Tow"


@pytest.mark.parametrize("note", ["none", "N/A", "nothing", "Unknown."])
async def test_a_placeholder_note_after_the_booking_adds_nothing(
    note: str, fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    await save(database, SaveDetailsRequest(conversation_id=CALL, special_notes=note))
    await save(database, booking(special_notes=note))
    assert saved_details(fake)["special_notes"] == "keys with the caller"


async def test_a_short_note_inside_a_longer_one_is_still_added(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    await save(database, SaveDetailsRequest(conversation_id=CALL, special_notes="keys"))
    assert saved_details(fake)["special_notes"] == "keys with the caller; keys"


def a_while_later(fake: SqliteD1) -> None:
    """As if the job's last save was a minute ago."""
    fake.connection.execute("UPDATE jobs SET updated_at = datetime('now', '-60 seconds')")


async def test_the_same_booking_a_while_later_gets_only_the_goodbye(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    a_while_later(fake)
    # The caller heard the close and said "that's it", and the agent saved again anyway.
    answer = await save(database, booking())
    assert ALL_SET not in answer.message_for_agent
    assert "Nothing new to add" in answer.message_for_agent
    assert SEE_YOU in answer.message_for_agent


async def test_details_that_dont_change_the_trip_can_be_added_after_the_booking(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    a_while_later(fake)
    answer = await save(
        database,
        SaveDetailsRequest(
            conversation_id=CALL, key_location="under the seat", contact2_phone="2135550199"
        ),
    )
    assert "It's added" in answer.message_for_agent
    details = saved_details(fake)
    assert details["key_location"] == "under the seat"
    assert details["contact2_phone_last4"] == "0199"


async def test_full_notes_keep_the_newest_words(fake: SqliteD1, database: D1Database) -> None:
    await priced(database)
    await save(database, booking())
    for letter in "abcdef":
        await save(database, SaveDetailsRequest(conversation_id=CALL, special_notes=letter * 290))
    notes = saved_details(fake)["special_notes"]
    assert len(notes) == 1000
    assert notes.endswith("f" * 290)


async def test_another_address_spelling_alone_is_not_another_job(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    a_while_later(fake)
    resent = booking(
        pickup_address="Bluebird Stadium, 500 Home Run Ave",
        pickup_lat=None,
        dropoff_lat=None,
        special_notes="gate 12",
    )
    answer = await save(database, resent)
    assert answer.need is None
    assert saved_details(fake)["special_notes"] == "keys with the caller; gate 12"


async def test_another_car_on_the_booked_trip_is_another_job(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking())
    answer = await save(database, booking(vehicle_make="Toyota", vehicle_model="Camry"))
    assert answer.need == "job2"
    assert ALL_SET not in answer.message_for_agent
    assert saved_details(fake)["vehicle_make"] == "Honda"


# ---------------------------------------------------------------- stops


async def test_a_stop_can_be_taken_off_again(fake: SqliteD1, database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    stop = {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812}
    answer = await save(database, booking(stops=[stop]))
    assert answer.need == "requote"
    # The caller drops the stop; the price for the trip without it still stands.
    answer = await save(database, booking(stops=[]))
    assert answer.status == "booked"
    assert saved_details(fake)["stops"] == []


async def test_no_stops_said_as_none_also_takes_it_off(database: D1Database) -> None:
    await priced(database, **STADIUM_TO_PIER)
    stop = {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812}
    await save(database, booking(stops=[stop]))
    answer = await save(database, booking(stops="none"))
    assert answer.status == "booked"


async def test_stops_never_matter_for_roadside_help(database: D1Database) -> None:
    stop = {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812}
    await save(database, booking(caller_intent="other", stops=[stop]))
    await priced(database, reason="Jump Start", pickup_lat=34.0612345, pickup_lng=-118.2212345)
    answer = await save(database, booking(reason="Jump Start", dropoff_address=None))
    assert answer.status == "booked"


# ---------------------------------------------------------------- later saves


async def test_a_blank_or_missing_detail_never_erases_an_earlier_one(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    await save(database, booking(vehicle_color="", vehicle_make=None, contact_name="unknown"))
    details = saved_details(fake)
    assert details["vehicle_color"] == "gray"
    assert details["vehicle_make"] == "Honda"


async def test_unknown_never_replaces_a_real_answer_but_fills_a_gap(
    fake: SqliteD1, database: D1Database
) -> None:
    # Before the booking (no price yet), so later saves are merged in.
    await save(database, booking(caller_intent="other", neutral=None))
    await save(
        database,
        booking(
            caller_intent="other",
            contact_name="unknown",
            vehicle_color="N/A",
            neutral="unknown",
            problem="not sure",
        ),
    )
    details = saved_details(fake)
    assert details["contact_name"] == "Pat Example"
    assert details["vehicle_color"] == "gray"
    assert details["neutral"] == "unknown"  # nothing was known before, so it fills the gap
    assert details["problem"] == "not sure"


async def test_the_booking_saved_again_with_one_more_detail_still_gets_the_close(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    # The first answer never reached the agent, so it saves the booking again.
    answer = await save(database, booking(vehicle_spot="Parking lot", dropoff_address="X"))
    assert ALL_SET in answer.message_for_agent
    details = saved_details(fake)
    assert details["vehicle_spot"] == "Parking lot"  # doesn't change the trip: added
    assert details["dropoff_address"] == "Pelican Pier"  # the trip is frozen
    assert rows(fake)[0]["saves"] == 2


async def test_a_note_after_the_booking_is_added_and_gets_only_the_goodbye(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(
        database,
        SaveDetailsRequest(
            conversation_id=CALL, caller_intent="other", special_notes="gate code 1234"
        ),
    )
    assert answer.ok and answer.status == "booked"
    assert SEE_YOU in answer.message_for_agent
    assert "inside end_call" in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent
    assert saved_details(fake)["special_notes"] == "keys with the caller; gate code 1234"


async def test_a_note_said_again_is_not_added_twice(fake: SqliteD1, database: D1Database) -> None:
    await priced(database)
    await save(database, booking())
    note = SaveDetailsRequest(conversation_id=CALL, special_notes="gate code 1234")
    for _ in range(2):
        answer = await save(database, note)
        # Both times only the goodbye: the caller already heard the all-set line.
        assert ALL_SET not in answer.message_for_agent
        assert SEE_YOU in answer.message_for_agent
    assert saved_details(fake)["special_notes"] == "keys with the caller; gate code 1234"


async def test_a_note_that_repeats_the_old_one_is_kept_once(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(
        database,
        SaveDetailsRequest(conversation_id=CALL, special_notes="keys with the caller, gate 12"),
    )
    assert SEE_YOU in answer.message_for_agent
    assert saved_details(fake)["special_notes"] == "keys with the caller, gate 12"


async def test_notes_after_the_booking_stay_short(fake: SqliteD1, database: D1Database) -> None:
    await priced(database)
    await save(database, booking())
    for number in range(20):
        await save(
            database,
            SaveDetailsRequest(conversation_id=CALL, special_notes="x" * 290 + str(number)),
        )
    assert len(saved_details(fake)["special_notes"]) <= 1000


async def test_a_change_with_nothing_booked_gets_the_demo_line(
    fake: SqliteD1, database: D1Database
) -> None:
    answer = await save(
        database,
        SaveDetailsRequest(
            conversation_id=CALL, caller_intent="change", change_asked=True, special_notes="x"
        ),
    )
    assert "only set up new jobs" in answer.message_for_agent
    assert rows(fake) == []


async def test_a_change_asked_before_the_booking_is_not_kept(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking(caller_intent="other", change_asked=True))
    await save(database, booking())
    assert "change_asked" not in saved_details(fake)


async def test_a_change_after_the_booking_goes_to_the_office(database: D1Database) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(
        database,
        SaveDetailsRequest(
            conversation_id=CALL, change_asked=True, special_notes="drop it at the Tulip Bowl"
        ),
    )
    assert answer.status == "booked"
    assert "office will call you right back" in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent


async def test_a_booking_never_goes_back_to_a_quote(fake: SqliteD1, database: D1Database) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(database, booking(caller_intent="quote", special_notes="call first"))
    assert answer.status == "booked"
    assert rows(fake)[0]["status"] == "booked"


async def test_a_second_job_is_its_own_row_and_gets_a_short_close(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await priced(database, job=2, cents=6500)
    await save(database, booking())
    answer = await save(database, booking(job=2, reason="Jump Start", dropoff_address=None))
    assert answer.status == "booked"
    assert "all set on that one too" in answer.message_for_agent
    assert "end_call" in answer.message_for_agent  # only to say there's none
    assert [row["price_cents"] for row in rows(fake)] == [16000, 6500]


# ---------------------------------------------------------------- the other closes


async def test_someone_else_with_the_car_gets_take_care(database: D1Database) -> None:
    await priced(database)
    someone_else = booking(for_someone_else=True, driver_calls="other", contact2_phone="2135550199")
    answer = await save(database, someone_else)
    assert answer.status == "booked"
    assert TAKE_CARE in answer.message_for_agent
    assert SEE_YOU not in answer.message_for_agent


async def test_an_unattended_pickup_gets_the_payment_link_close(database: D1Database) -> None:
    await priced(database)
    answer = await save(database, booking(unattended="yes", key_location="under the seat"))
    assert "payment link" in answer.message_for_agent


async def test_a_kept_quote_gets_the_call_back_goodbye(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, booking(caller_intent="quote"))
    assert answer.ok and answer.status == "quote"
    assert CALL_BACK_GOODBYE in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent
    assert rows(fake)[0]["price_cents"] == 16000


async def test_details_with_no_price_get_the_talk_soon_goodbye(database: D1Database) -> None:
    answer = await save(database, booking(caller_intent="quote", dropoff_address=None))
    assert answer.status == "callback"
    assert TALK_SOON in answer.message_for_agent


async def test_a_kept_price_is_dropped_when_the_trip_changes(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database, **STADIUM_TO_PIER)
    await save(database, booking(caller_intent="quote"))
    assert rows(fake)[0]["price_cents"] == 16000
    tulip_bowl = {"dropoff_address": "Tulip Bowl", "dropoff_lat": 34.19, "dropoff_lng": -118.15}
    await save(database, booking(caller_intent="other", **tulip_bowl))
    [row] = rows(fake)
    assert row["status"] == "callback"  # the $160 was for the pier, not the Tulip Bowl
    assert row["price_cents"] is None
    assert row["priced_trip"] is None
    assert row["breakdown"] is None


async def test_a_cancel_after_the_booking_gets_the_demo_line_not_a_goodbye(
    database: D1Database,
) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(
        database,
        SaveDetailsRequest(conversation_id=CALL, caller_intent="cancel", cancel_reason="started"),
    )
    assert "only set up new jobs" in answer.message_for_agent
    assert SEE_YOU not in answer.message_for_agent
    assert "end_call" not in answer.message_for_agent


@pytest.mark.parametrize(
    "fields",
    [{"caller_intent": "cancel", "cancel_reason": "got it started"}, {"caller_intent": "status"}],
)
async def test_a_cancel_or_status_alone_makes_no_job(
    fields: dict[str, Any], fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, SaveDetailsRequest(conversation_id=CALL, **fields))
    assert "only set up new jobs" in answer.message_for_agent
    assert rows(fake) == []


@pytest.mark.parametrize("intent", ["", "booking"])
async def test_a_yes_without_book_is_never_called_booked(intent: str, database: D1Database) -> None:
    await priced(database)
    answer = await save(database, booking(caller_intent=intent))
    assert answer.status == "quote"
    assert "never tell them it's booked" in answer.message_for_agent
    assert 'caller_intent "book"' in answer.message_for_agent


@pytest.mark.parametrize("intent", ["cancel", "change", "status"])
async def test_cancels_and_changes_change_nothing(
    intent: str, fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking())
    answer = await save(database, SaveDetailsRequest(conversation_id=CALL, caller_intent=intent))
    assert not answer.saved
    assert "only set up new jobs" in answer.message_for_agent
    [row] = rows(fake)
    assert row["status"] == "booked"
    assert row["saves"] == 1


# ---------------------------------------------------------------- what is never saved


async def test_phone_numbers_keep_only_their_last_4_digits(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking(contact2_name="Sam", contact2_phone="213-555-0199"))
    details = saved_details(fake)
    assert details["contact_phone_last4"] == "0147"
    assert details["contact2_phone_last4"] == "0199"
    assert details["contact_name"] == "Pat Example"
    text = json.dumps(rows(fake))
    assert "555" not in text
    assert "3105550147" not in text


async def test_a_phone_call_save_with_nothing_else_makes_no_booking(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    answer = await save(
        database,
        SaveDetailsRequest(conversation_id=CALL, caller_intent="book", caller_phone="+13105550147"),
    )
    assert answer.need == "details"
    assert ALL_SET not in answer.message_for_agent
    assert rows(fake) == []


async def test_the_number_they_call_from_never_replaces_a_number_they_said(
    fake: SqliteD1, database: D1Database
) -> None:
    await save(database, booking(caller_intent="other", contact_phone="310-555-0147"))
    await priced(database)
    await save(database, booking(contact_phone=None, caller_phone="+1 213-555-0123"))
    assert saved_details(fake)["contact_phone_last4"] == "0147"


@pytest.mark.parametrize("intent", ["other", ""])
async def test_a_priced_job_saved_without_book_is_never_called_booked(
    intent: str, database: D1Database
) -> None:
    await priced(database)
    answer = await save(database, booking(caller_intent=intent))
    assert answer.status == "quote"
    assert "never tell them it's booked" in answer.message_for_agent


async def test_the_number_they_call_from_gives_the_last_4_when_none_was_said(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking(contact_phone=None, caller_phone="+1 (213) 555-0123"))
    details = saved_details(fake)
    assert details["contact_phone_last4"] == "0123"
    assert "555" not in json.dumps(rows(fake))


async def test_a_claim_number_and_the_callers_intent_are_never_saved(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking(insurance_claim="CLM-778899", insurance_company="Example Mutual"))
    details = saved_details(fake)
    assert "insurance_claim" not in details
    assert "caller_intent" not in details
    assert details["insurance_company"] == "Example Mutual"


async def test_a_save_with_nothing_in_it_makes_no_job(fake: SqliteD1, database: D1Database) -> None:
    answer = await save(database, SaveDetailsRequest(conversation_id=CALL, caller_intent="book"))
    assert not answer.saved
    assert answer.need == "details"
    assert ALL_SET not in answer.message_for_agent
    assert rows(fake) == []


async def test_map_points_outside_the_area_are_left_out(
    fake: SqliteD1, database: D1Database
) -> None:
    await save(
        database,
        booking(
            pickup_lat=36.17,  # Las Vegas: not in Los Angeles County
            pickup_lng=-115.14,
            dropoff_lat=40.71,  # New York: not in California
            dropoff_lng=-74.0,
            stops=[
                {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812},
                {"address": "Somewhere", "lat": 0, "lng": 0},
            ],
        ),
    )
    details = saved_details(fake)
    assert "pickup_lat" not in details and "pickup_lng" not in details
    assert "dropoff_lat" not in details and "dropoff_lng" not in details
    assert details["pickup_address"] == "Bluebird Stadium"
    assert details["stops"] == [
        {"address": "Poppy and Weston", "lat": 34.0512, "lng": -118.3812},
        {"address": "Somewhere"},
    ]


async def test_half_a_map_point_is_left_out(fake: SqliteD1, database: D1Database) -> None:
    await save(database, booking(pickup_lng=None))
    assert "pickup_lat" not in saved_details(fake)


async def test_without_a_call_id_nothing_is_saved(fake: SqliteD1, database: D1Database) -> None:
    for call_id in ["", "unknown", "undefined", "{{system__conversation_id}}"]:
        answer = await save(database, booking(conversation_id=call_id))
        assert not answer.ok and not answer.saved
        assert answer.need == "call_id"
        assert "never tell them it's booked" in answer.message_for_agent
        assert TALK_SOON in answer.message_for_agent
    assert rows(fake) == []


# ---------------------------------------------------------------- odd values never stop a save


def test_odd_values_count_as_not_said() -> None:
    request = SaveDetailsRequest.model_validate(
        {
            "conversation_id": CALL,
            "caller_intent": "BOOK.",
            "reason": "tow",
            "vehicle_spot": "my garage",
            "neutral": "Yes.",
            "driver_calls": "everyone",
            "job": "abc",
            "stops": "none",  # no stops
            "pickup_lat": "unknown",
            "needs_winching": "maybe",
            "contact_phone": "call me maybe",
            "length_ft": {"feet": 20},
            "vehicle_year": 2015,
        }
    )
    assert request.caller_intent == "book"
    assert request.reason == "Tow"
    assert request.vehicle_spot == ""
    assert request.neutral == "yes"
    assert request.driver_calls == ""
    assert request.job is None
    assert request.stops == []
    assert request.pickup_lat is None
    assert request.needs_winching is None
    assert request.contact_phone == ""
    assert request.length_ft is None
    assert request.vehicle_year == "2015"


def test_a_phone_number_sent_as_a_number_keeps_its_own_digits() -> None:
    assert SaveDetailsRequest(contact_phone=3105550147.0).contact_phone == "3105550147"  # type: ignore[arg-type]
    assert SaveDetailsRequest(contact_phone=3105550147).contact_phone == "3105550147"  # type: ignore[arg-type]


def test_stops_that_are_neither_a_list_nor_none_count_as_not_said() -> None:
    assert SaveDetailsRequest.model_validate({"stops": "the gas station"}).stops is None
    assert SaveDetailsRequest.model_validate({"stops": 3}).stops is None


def test_stops_that_are_not_objects_are_left_out() -> None:
    request = SaveDetailsRequest.model_validate(
        {"stops": ["the gas station", {"address": "Poppy and Weston", "lat": 34.05, "lng": -118.3}]}
    )
    assert request.stops is not None
    assert [stop.address for stop in request.stops] == ["Poppy and Weston"]


def test_nothing_is_required() -> None:
    """Like the tool settings: a required field would make every save fail."""
    assert not any(field.is_required() for field in SaveDetailsRequest.model_fields.values())
    assert not any(field.is_required() for field in HoldRequest.model_fields.values())


# ---------------------------------------------------------------- problems and waits


async def test_a_failing_database_gets_the_try_again_words() -> None:
    class Broken(D1Database):
        async def last_quote(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("D1 is down")

    answer = await save(Broken(SqliteD1()), booking())
    assert not answer.ok and not answer.saved
    assert answer.need == "retry"
    assert "once more" in answer.message_for_agent
    assert ALL_SET not in answer.message_for_agent
    assert answer.message_for_agent.endswith(IN_THEIR_LANGUAGE)


async def test_a_database_that_never_answers_still_gets_words_in_time() -> None:
    class Stuck(D1Database):
        async def get_job(self, conversation_id: str, job: int) -> SavedJob | None:
            await asyncio.sleep(60)
            return None

    started = time.monotonic()
    timing = Timing(booking_seconds=0, other_seconds=0, problem_seconds=0, tool_seconds=0.2)
    answer = await save_call_details(booking(), Stuck(SqliteD1()), timing)
    assert time.monotonic() - started < 1
    assert answer.need == "retry"


async def test_a_booking_waits_for_the_agents_saving_line(database: D1Database) -> None:
    await priced(database)
    timing = Timing(booking_seconds=0.3, other_seconds=0, problem_seconds=0)
    started = time.monotonic()
    await save_call_details(booking(), database, timing)
    assert time.monotonic() - started >= 0.3


async def test_other_saves_wait_only_for_a_short_line(database: D1Database) -> None:
    timing = Timing(booking_seconds=5, other_seconds=0.2, problem_seconds=5)
    started = time.monotonic()
    await save_call_details(booking(caller_intent="quote"), database, timing)
    assert 0.2 <= time.monotonic() - started < 1


async def test_quoted_lines_are_said_in_the_callers_language(database: D1Database) -> None:
    await priced(database)
    answer = await save(database, booking())
    assert answer.message_for_agent.endswith(IN_THEIR_LANGUAGE)


# ---------------------------------------------------------------- the hold


async def test_the_hold_tells_the_agent_to_wait_quietly() -> None:
    answer = await caller_asked_to_wait(HoldRequest(conversation_id=CALL))
    assert answer.ok
    assert "skip_turn" in answer.message_for_agent
    assert "no words" in answer.message_for_agent


async def test_a_long_number_in_any_text_is_saved_with_only_its_last_4_digits(
    fake: SqliteD1, database: D1Database
) -> None:
    """A field added later is covered too, unless it's put on the SAVED_AS_SAID list."""
    said = "my wife, 310-555-0222"
    texts = {
        name: said
        for name, field in SaveDetailsRequest.model_fields.items()
        if field.default == "" and name not in NOT_SAVED_FIELDS | SAVED_AS_SAID
    }
    await save(database, SaveDetailsRequest.model_validate({"conversation_id": CALL, **texts}))
    details = saved_details(fake)
    assert "555-0222" not in json.dumps(details)
    for name in ("special_notes", "problem", "key_location", "contact_name", "insurance_company"):
        assert details[name] == "my wife, [number ending in 0222]"


async def test_an_address_a_date_and_a_vehicle_are_saved_whole(
    fake: SqliteD1, database: D1Database
) -> None:
    whole = {
        "pickup_address": "10250 90067-1234 St",
        "scheduled_at": "2026-12-25T09:00:00",
        "vehicle_year": "2015-2016",
    }
    await save(database, SaveDetailsRequest.model_validate({"conversation_id": CALL, **whole}))
    assert saved_details(fake).items() >= whole.items()


async def test_the_same_note_sent_twice_is_still_kept_once(
    fake: SqliteD1, database: D1Database
) -> None:
    await priced(database)
    await save(database, booking(special_notes="wife: 310-555-0222"))
    await save(database, booking(caller_intent="other", special_notes="wife: 310-555-0222"))
    assert saved_details(fake)["special_notes"] == "wife: [number ending in 0222]"

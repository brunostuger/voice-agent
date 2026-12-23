"""Tests for the demo's front door: visitors, call limits, phone codes and the robot check.

The database is SQLite in memory running the app's real SQL (sqlite_d1.py).
"""

import asyncio
import hashlib
import itertools
import random
import secrets
from typing import Literal

import pytest

from sqlite_d1 import SqliteD1
from towdemo import budget, turnstile, visitors
from towdemo.database import D1Database, LiveCode
from towdemo.google import HttpError, JsonObject
from towdemo.turnstile import CALL, VISIT, RobotCheckDownError, passed_robot_check
from towdemo.visitors import (
    LIMITS,
    CallsLeft,
    RobotCheckFailedError,
    calls_left,
    get_code,
    new_ticket,
    open_visit,
    scramble_address,
    scramble_phone,
    start_call,
    use_code,
    visitor_id,
)

pytestmark = pytest.mark.anyio

SECRET = "a-test-secret-of-twenty-plus-characters"
DAY = "2026-12-07"
HOME = "203.0.113.7"
CAFE = "198.51.100.20"
PHONE = scramble_phone("+1 (424) 555-0100", SECRET)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def same_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs on one fixed day, so a test running at midnight never changes days."""
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: DAY)


class Front:
    """One test's database, with shortcuts for visitors and their calls."""

    def __init__(self) -> None:
        self.sqlite = SqliteD1()
        self.database = D1Database(self.sqlite)
        self.robot_checks = 0

    async def visitor(self, address: str = HOME) -> str:
        """A new visitor who passed the robot check."""
        visit = await open_visit(self.database, "", key(address), self.passed)
        return visit.visitor_id

    async def passed(self) -> bool:
        self.robot_checks += 1
        return True

    async def call(
        self, visitor: str, address: str = HOME, conversation_id: str = "", phone: str = ""
    ) -> bool:
        way: Literal["browser", "phone"] = "phone" if phone else "browser"
        return await start_call(
            self.database,
            visitor,
            key(address),
            way,
            conversation_id=conversation_id,
            phone_key=phone,
        )

    def calls_written(self) -> int:
        return int(self.sqlite.connection.execute("SELECT count(*) FROM demo_calls").fetchone()[0])

    def sql(self, statement: str, *values: object) -> None:
        self.sqlite.connection.execute(statement, values)
        self.sqlite.connection.commit()


def key(address: str) -> str:
    return scramble_address(address, SECRET)


# The ticket and the visitor's id


def test_a_new_ticket_is_long_and_random() -> None:
    tickets = {new_ticket() for _ in range(100)}
    assert len(tickets) == 100
    assert all(len(ticket) == 43 for ticket in tickets)


def test_the_visitor_id_is_the_tickets_fingerprint_never_the_ticket() -> None:
    ticket = new_ticket()
    assert visitor_id(ticket) == hashlib.sha256(ticket.encode()).hexdigest()
    assert ticket not in (visitor_id(ticket) or "")


@pytest.mark.parametrize(
    "ticket",
    ["", "short", "a" * 42, "a" * 44, "a" * 42 + "!", "a" * 42 + " ", " " + "a" * 42, "ü" * 43],
)
def test_anything_that_isnt_a_ticket_has_no_visitor_id(ticket: str) -> None:
    assert visitor_id(ticket) is None


# Scrambled internet addresses


def test_an_address_is_scrambled_the_same_way_every_time() -> None:
    assert key(HOME) == key(HOME) == key(f" {HOME} ")
    assert key(HOME) != key(CAFE)
    assert HOME not in key(HOME)
    assert len(key(HOME)) == 64


def test_another_secret_scrambles_an_address_differently() -> None:
    assert scramble_address(HOME, SECRET) != scramble_address(HOME, SECRET + "x")


def test_one_home_line_counts_as_one_address_with_ipv6() -> None:
    # A home line often gets a whole /56 block and can switch addresses inside it at will.
    assert key("2001:db8:1:200::1") == key("2001:db8:1:200:ffff:abcd:1234:5678")
    assert key("2001:db8:1:200::1") == key("2001:db8:1:2ff::1")
    assert key("2001:db8:1:200::1") != key("2001:db8:1:300::1")


def test_an_ipv4_address_written_as_ipv6_is_the_same_address() -> None:
    assert key("::ffff:203.0.113.7") == key(HOME)


@pytest.mark.parametrize("address", ["", "unknown", "203.0.113", "300.1.1.1", "localhost"])
def test_something_that_isnt_an_address_is_refused(address: str) -> None:
    with pytest.raises(ValueError):
        key(address)


@pytest.mark.parametrize("secret", ["", "short", "x" * 19])
def test_no_address_is_scrambled_with_a_missing_or_short_secret(secret: str) -> None:
    with pytest.raises(ValueError):
        scramble_address(HOME, secret)


# Scrambled phone numbers


def test_a_phone_number_is_scrambled_from_its_digits_only() -> None:
    assert PHONE == scramble_phone("+14245550100", SECRET) == scramble_phone("14245550100", SECRET)
    assert scramble_phone("+14245550101", SECRET) != PHONE
    assert "4245550100" not in PHONE
    # A number and an address with the same digits never get the same key.
    assert scramble_phone("1234", SECRET) != scramble_address("0.0.4.210", SECRET)


@pytest.mark.parametrize("number", ["", "Anonymous", "+", "() -"])
def test_something_without_digits_isnt_a_phone_number(number: str) -> None:
    with pytest.raises(ValueError):
        scramble_phone(number, SECRET)


def test_no_number_is_scrambled_with_a_short_secret() -> None:
    with pytest.raises(ValueError):
        scramble_phone("+14245550100", "short")


# Opening a visit


async def test_a_new_visitor_passes_the_robot_check_and_gets_a_ticket() -> None:
    front = Front()
    visit = await open_visit(front.database, "", key(HOME), front.passed)
    assert front.robot_checks == 1
    assert visit.new_ticket is not None
    assert visit.visitor_id == visitor_id(visit.new_ticket)
    assert visit.left == CallsLeft(yours=2, demo=20)
    assert await front.database.visitor_known(visit.visitor_id, visitors.VISITOR_DAYS)


async def test_a_working_ticket_is_kept_without_another_robot_check() -> None:
    front = Front()
    first = await open_visit(front.database, "", key(HOME), front.passed)
    assert first.new_ticket is not None
    again = await open_visit(front.database, first.new_ticket, key(HOME), front.passed)
    assert front.robot_checks == 1
    assert again.new_ticket is None
    assert again.visitor_id == first.visitor_id


async def test_a_made_up_ticket_needs_the_robot_check_and_gets_a_new_one() -> None:
    front = Front()
    made_up = new_ticket()
    visit = await open_visit(front.database, made_up, key(HOME), front.passed)
    assert front.robot_checks == 1
    assert visit.new_ticket not in (None, made_up)


async def test_a_ticket_older_than_30_days_is_replaced() -> None:
    front = Front()
    first = await open_visit(front.database, "", key(HOME), front.passed)
    assert first.new_ticket is not None
    front.sql("UPDATE visitors SET made_at = datetime('now', '-31 days')")
    again = await open_visit(front.database, first.new_ticket, key(HOME), front.passed)
    assert front.robot_checks == 2
    assert again.new_ticket is not None
    assert again.visitor_id != first.visitor_id


async def test_failing_the_robot_check_gives_no_ticket_and_saves_nothing() -> None:
    front = Front()

    async def failed() -> bool:
        return False

    with pytest.raises(RobotCheckFailedError):
        await open_visit(front.database, "", key(HOME), failed)
    assert front.sqlite.connection.execute("SELECT count(*) FROM visitors").fetchone()[0] == 0


# The call limits


async def test_each_visitor_gets_two_calls_a_day() -> None:
    front = Front()
    visitor = await front.visitor()
    assert await front.call(visitor)
    assert (await calls_left(front.database, visitor, key(HOME))).yours == 1
    assert await front.call(visitor)
    assert not await front.call(visitor)
    assert await calls_left(front.database, visitor, key(HOME)) == CallsLeft(yours=0, demo=18)
    assert front.calls_written() == 2


async def test_two_people_behind_one_address_each_get_two_calls() -> None:
    # An office or a phone network can put many people behind one internet address.
    front = Front()
    first, second = await front.visitor(), await front.visitor()
    assert await front.call(first)
    assert await front.call(first)
    assert (await calls_left(front.database, second, key(HOME))).yours == 2
    assert await front.call(second)
    assert await front.call(second)


async def test_clearing_cookies_gives_at_most_four_calls_from_one_address() -> None:
    front = Front()
    for _ in range(LIMITS.per_address):
        assert await front.call(await front.visitor())
    fresh = await front.visitor()
    assert not await front.call(fresh)
    assert (await calls_left(front.database, fresh, key(HOME))).yours == 0


async def test_moving_to_another_address_doesnt_give_more_calls_with_the_same_ticket() -> None:
    front = Front()
    visitor = await front.visitor()
    assert await front.call(visitor, HOME)
    assert await front.call(visitor, CAFE)
    assert not await front.call(visitor, "192.0.2.1")


async def test_a_phone_number_counts_too() -> None:
    front = Front()
    assert await front.call(await front.visitor(HOME), HOME, phone=PHONE)
    assert await front.call(await front.visitor(CAFE), CAFE, phone=PHONE)
    assert not await front.call(await front.visitor("192.0.2.1"), "192.0.2.1", phone=PHONE)
    # Browser calls have no number, so they never count against each other that way.
    assert await front.call(await front.visitor("192.0.2.2"), "192.0.2.2")
    assert await front.call(await front.visitor("192.0.2.3"), "192.0.2.3")


async def test_the_whole_demo_gets_twenty_calls_a_day() -> None:
    front = Front()
    for number in range(LIMITS.per_day):
        assert await front.call(await front.visitor(f"192.0.2.{number}"), f"192.0.2.{number}")
    newcomer = await front.visitor(CAFE)
    assert not await front.call(newcomer, CAFE)
    assert await calls_left(front.database, newcomer, key(CAFE)) == CallsLeft(yours=0, demo=0)


async def test_the_limits_start_over_the_next_day(monkeypatch: pytest.MonkeyPatch) -> None:
    front = Front()
    visitor = await front.visitor()
    assert await front.call(visitor)
    assert await front.call(visitor)
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-08")
    assert await calls_left(front.database, visitor, key(HOME)) == CallsLeft(yours=2, demo=20)
    assert await front.call(visitor)


async def test_the_month_has_300_minutes_and_each_call_counts_as_5_until_its_length_is_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    front = Front()
    # 59 calls earlier this month: 295 minutes, room for one more 5-minute call.
    for number in range(59):
        front.sql(
            "INSERT INTO demo_calls (visitor_id, address_key, way, day, month)"
            " VALUES (?, ?, 'browser', '2026-12-01', '2026-12')",
            f"old-{number}",
            f"old-{number}",
        )
    visitor = await front.visitor()
    assert await calls_left(front.database, visitor, key(HOME)) == CallsLeft(yours=1, demo=1)
    assert await front.call(visitor)
    assert await calls_left(front.database, visitor, key(HOME)) == CallsLeft(yours=0, demo=0)
    assert not await front.call(await front.visitor(CAFE), CAFE)
    # Once the real lengths are known (2 minutes each), the room comes back.
    front.sql("UPDATE demo_calls SET minutes = 2")
    assert (await calls_left(front.database, visitor, key(HOME))).demo == LIMITS.per_day - 1
    # A new month starts over.
    front.sql("UPDATE demo_calls SET minutes = NULL")
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2027-01-01")
    assert (await calls_left(front.database, visitor, key(HOME))).demo == LIMITS.per_day


async def test_the_same_call_is_counted_once() -> None:
    front = Front()
    visitor = await front.visitor()
    assert await front.call(visitor, conversation_id="conv_abc")
    assert await front.call(visitor, conversation_id="conv_abc")  # asked again: still started
    assert front.calls_written() == 1
    assert (await calls_left(front.database, visitor, key(HOME))).yours == 1


async def test_another_visitors_call_id_doesnt_count_as_started() -> None:
    front = Front()
    assert await front.call(await front.visitor(HOME), HOME, conversation_id="conv_abc")
    assert not await front.call(await front.visitor(CAFE), CAFE, conversation_id="conv_abc")
    assert front.calls_written() == 1


async def test_calls_started_at_the_same_moment_never_go_over_a_visitors_limit() -> None:
    front = Front()
    visitor = await front.visitor()
    results = await asyncio.gather(*(front.call(visitor) for _ in range(30)))
    assert results.count(True) == LIMITS.per_visitor
    assert front.calls_written() == LIMITS.per_visitor


async def test_calls_started_at_the_same_moment_never_go_over_an_addresss_limit() -> None:
    front = Front()
    people = [await front.visitor() for _ in range(30)]
    results = await asyncio.gather(*(front.call(person) for person in people))
    assert results.count(True) == LIMITS.per_address
    assert front.calls_written() == LIMITS.per_address


async def test_the_page_and_the_check_always_agree(monkeypatch: pytest.MonkeyPatch) -> None:
    # The page's "calls left" and the database's check are worked out separately, so a
    # few hundred random calls check that a call starts exactly when the page says it can.
    front = Front()
    # Earlier this month: 44 calls of 3 minutes, so 168 minutes are left, room for 33 calls
    # of 5 minutes with 3 minutes too few for another.
    for number in range(44):
        front.sql(
            "INSERT INTO demo_calls (visitor_id, address_key, way, day, month, minutes)"
            " VALUES (?, ?, 'browser', '2026-12-28', '2026-12', 3)",
            f"old-{number}",
            f"old-{number}",
        )
    chance = random.Random(7)
    addresses = [f"192.0.2.{number}" for number in range(1, 9)]
    people = [(await front.visitor(where), where) for where in addresses * 2]
    phones = ["", "", PHONE, scramble_phone("+14245550199", SECRET)]
    started_on: dict[str, int] = {}
    alone: set[str] = set()  # each limit that was, at some step, the only one full
    for step in range(400):
        if step % 80 == 0:  # a new day every 80 steps, in the same month
            day = f"2026-12-0{step // 80 + 1}"
            monkeypatch.setattr(budget, "los_angeles_day", lambda now=None, day=day: day)
        person, home = chance.choice(people)
        where = chance.choice([home, *addresses])
        phone = chance.choice(phones)
        left = await calls_left(front.database, person, key(where), phone)
        counts = await front.database.count_calls(
            day, "2026-12", person, key(where), phone, LIMITS.minutes_per_call
        )
        full = {
            name
            for name, is_full in {
                "ticket": counts.by_ticket >= LIMITS.per_visitor,
                "phone": counts.by_phone >= LIMITS.per_visitor,
                "address": counts.by_address >= LIMITS.per_address,
                "day": counts.today >= LIMITS.per_day,
                "month": counts.month_minutes + LIMITS.minutes_per_call > LIMITS.minutes_per_month,
            }.items()
            if is_full
        }
        started = await front.call(person, where, phone=phone)
        assert started == (left.yours > 0) == (not full), step
        if len(full) == 1:
            alone |= full
        started_on[day] = started_on.get(day, 0) + started
    # Every limit was, at some step, the only reason a call was refused.
    assert alone == {"ticket", "phone", "address", "day", "month"}
    # The demo's own limits were both reached: the first day's 20, then the month's minutes.
    assert started_on["2026-12-01"] == LIMITS.per_day
    assert sum(started_on.values()) == 33

    front = Front()
    people = [(await front.visitor(f"192.0.2.{n}"), f"192.0.2.{n}") for n in range(30)]
    results = await asyncio.gather(*(front.call(person, where) for person, where in people))
    assert results.count(True) == LIMITS.per_day
    assert front.calls_written() == LIMITS.per_day


# Phone codes


async def test_a_visitor_gets_a_four_digit_code_that_works_once() -> None:
    front = Front()
    visitor = await front.visitor()
    code = await get_code(front.database, visitor, key(HOME))
    assert code is not None
    assert len(code.code) == 4 and code.code.isdigit()
    assert code.seconds_left == visitors.CODE_MINUTES * 60
    owner = await use_code(front.database, code.code)
    assert owner is not None
    assert (owner.visitor_id, owner.address_key) == (visitor, key(HOME))
    assert await use_code(front.database, code.code) is None


async def test_asking_again_gives_the_same_working_code() -> None:
    front = Front()
    visitor = await front.visitor()
    first = await get_code(front.database, visitor, key(HOME))
    again = await get_code(front.database, visitor, key(HOME))
    assert first is not None and again is not None
    assert again.code == first.code
    assert 0 < again.seconds_left <= first.seconds_left


async def test_a_used_code_is_followed_by_a_new_one() -> None:
    front = Front()
    visitor = await front.visitor()
    first = await get_code(front.database, visitor, key(HOME))
    assert first is not None
    assert await use_code(front.database, first.code) is not None
    assert await get_code(front.database, visitor, key(HOME)) is not None


async def test_a_code_stops_working_after_10_minutes() -> None:
    front = Front()
    visitor = await front.visitor()
    code = await get_code(front.database, visitor, key(HOME))
    assert code is not None
    front.sql("UPDATE phone_codes SET expires_at = datetime('now', '-1 seconds')")
    assert await use_code(front.database, code.code) is None
    assert await front.database.live_code(visitor, 0) is None


async def test_a_code_about_to_run_out_is_replaced_by_a_new_one() -> None:
    front = Front()
    visitor = await front.visitor()
    old = await get_code(front.database, visitor, key(HOME))
    assert old is not None
    front.sql("UPDATE phone_codes SET expires_at = datetime('now', '+60 seconds')")
    new = await get_code(front.database, visitor, key(HOME))
    assert new is not None
    assert new.code != old.code  # its digits stay taken while it still works
    assert new.seconds_left == visitors.CODE_MINUTES * 60
    assert await get_code(front.database, visitor, key(HOME)) == new
    # The old one still works for its last minute, for the same visitor.
    owner = await use_code(front.database, old.code)
    assert owner is not None and owner.visitor_id == visitor


async def test_no_code_without_calls_left() -> None:
    front = Front()
    visitor = await front.visitor()
    assert await front.call(visitor)
    assert await front.call(visitor)
    assert await get_code(front.database, visitor, key(HOME)) is None


async def test_two_working_codes_never_share_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    front = Front()
    # The second visitor's first draw hits the first visitor's code, so it draws again.
    draws = itertools.chain([1234, 1234, 5678], itertools.repeat(9999))
    monkeypatch.setattr(secrets, "randbelow", lambda _: next(draws))
    first = await get_code(front.database, await front.visitor(HOME), key(HOME))
    second = await get_code(front.database, await front.visitor(CAFE), key(CAFE))
    assert first is not None and second is not None
    assert (first.code, second.code) == ("1234", "5678")


def test_a_code_never_outlives_its_digits_rest() -> None:
    # The database only looks for the same digits among the codes of the last hour (add_code).
    assert visitors.CODE_MINUTES < 60


@pytest.mark.parametrize("how", ["used", "ran out"])
async def test_a_codes_digits_rest_for_an_hour(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Someone who types an old code late must never start another visitor's call."""
    front = Front()
    draws = itertools.chain([1234, 1234, 5678, 1234], itertools.repeat(9999))
    monkeypatch.setattr(secrets, "randbelow", lambda _: next(draws))
    first = await get_code(front.database, await front.visitor(HOME), key(HOME))
    assert first is not None and first.code == "1234"
    if how == "used":
        assert await use_code(front.database, "1234") is not None
    else:
        front.sql("UPDATE phone_codes SET expires_at = datetime('now', '-1 seconds')")
    second = await get_code(front.database, await front.visitor(CAFE), key(CAFE))
    assert second is not None and second.code == "5678"
    front.sql("UPDATE phone_codes SET made_at = datetime('now', '-61 minutes')")
    front.sql("UPDATE phone_codes SET expires_at = datetime('now', '-51 minutes')")
    third = await get_code(front.database, await front.visitor(CAFE), key(CAFE))
    assert third is not None and third.code == "1234"


async def test_giving_up_after_several_taken_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    front = Front()
    monkeypatch.setattr(secrets, "randbelow", lambda _: 42)
    assert await get_code(front.database, await front.visitor(HOME), key(HOME)) is not None
    with pytest.raises(RuntimeError):
        await get_code(front.database, await front.visitor(CAFE), key(CAFE))


async def test_codes_asked_for_at_the_same_moment_give_one_code() -> None:
    front = Front()
    visitor = await front.visitor()
    codes = await asyncio.gather(*(get_code(front.database, visitor, key(HOME)) for _ in range(10)))
    assert len({code.code for code in codes if code}) == 1
    live = front.sqlite.connection.execute("SELECT count(*) FROM phone_codes").fetchone()[0]
    assert live == 1


async def test_a_code_used_at_the_same_moment_twice_works_once() -> None:
    front = Front()
    code = await get_code(front.database, await front.visitor(), key(HOME))
    assert code is not None
    owners = await asyncio.gather(*(use_code(front.database, code.code) for _ in range(10)))
    assert len([owner for owner in owners if owner]) == 1


async def test_one_address_holds_only_a_few_working_codes() -> None:
    front = Front()
    codes = [
        await get_code(front.database, await front.visitor(), key(HOME))
        for _ in range(visitors.CODES_PER_ADDRESS)
    ]
    assert all(codes)
    with pytest.raises(visitors.TooManyCodesError):
        await get_code(front.database, await front.visitor(), key(HOME))
    # Another address isn't affected, and a used code frees its place.
    assert await get_code(front.database, await front.visitor(CAFE), key(CAFE)) is not None
    first = codes[0]
    assert first is not None and await use_code(front.database, first.code) is not None
    assert await get_code(front.database, await front.visitor(), key(HOME)) is not None


async def test_codes_asked_from_one_address_at_once_never_go_over_its_limit() -> None:
    front = Front()
    many = [await front.visitor() for _ in range(visitors.CODES_PER_ADDRESS + 4)]
    results = await asyncio.gather(
        *(get_code(front.database, visitor, key(HOME)) for visitor in many),
        return_exceptions=True,
    )
    assert len([code for code in results if isinstance(code, LiveCode)]) == (
        visitors.CODES_PER_ADDRESS
    )
    assert await front.database.live_codes_from(key(HOME)) == visitors.CODES_PER_ADDRESS


async def test_the_same_phone_call_is_written_once() -> None:
    front = Front()
    visitor = await front.visitor()
    sid = "CA" + "3" * 32
    assert await start_call(
        front.database,
        visitor,
        key(HOME),
        "phone",
        phone_key=PHONE,
        call_sid=sid,
        conversation_id="conv_first1234",
    )
    assert not await start_call(
        front.database,
        visitor,
        key(HOME),
        "phone",
        phone_key=PHONE,
        call_sid=sid,
        conversation_id="conv_second1234",
    )
    assert front.calls_written() == 1


async def test_a_phone_numbers_calls_left_count_only_that_number() -> None:
    front = Front()
    assert await visitors.phone_calls_left(front.database, PHONE) == CallsLeft(2, 20)
    assert await front.call(await front.visitor(), phone=PHONE)
    assert await visitors.phone_calls_left(front.database, PHONE) == CallsLeft(1, 19)
    assert await front.call(await front.visitor(CAFE), phone=PHONE)
    assert await visitors.phone_calls_left(front.database, PHONE) == CallsLeft(0, 18)
    other = scramble_phone("+13105550147", SECRET)
    assert await visitors.phone_calls_left(front.database, other) == CallsLeft(2, 18)


@pytest.mark.parametrize("typed", ["", "123", "12345", "12a4", "١٢٣٤", " 1234", "1234#"])
async def test_anything_but_four_digits_is_not_a_code(typed: str) -> None:
    front = Front()
    assert await use_code(front.database, typed) is None


# The robot check (Turnstile)


class FakeSiteverify:
    """Answers like Cloudflare's Siteverify, and remembers what it was asked.

    Unless a test sets its own answer, a token passes, and like a real widget's token it
    names the action it was made for: tokens that start with "call" are made for starting
    a call, every other one for opening a visit.
    """

    def __init__(self, answer: JsonObject | None = None, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.asked: list[JsonObject] = []
        self.pause = 0.0

    async def get_json(self, url: str, params: dict[str, str]) -> JsonObject:
        raise AssertionError("Siteverify is only ever posted to")

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        assert url == turnstile.SITEVERIFY_URL
        self.asked.append(body)
        await asyncio.sleep(self.pause)
        if self.error:
            raise self.error
        if self.answer is not None:
            return self.answer
        made_for = CALL if str(body["response"]).startswith("call") else VISIT
        return {"success": True, "hostname": "demo.brunostuger.com", "action": made_for}


async def test_a_good_token_from_our_site_passes() -> None:
    siteverify = FakeSiteverify()
    assert await passed_robot_check(siteverify, "robot-secret", "token", HOME, VISIT)
    assert siteverify.asked == [{"secret": "robot-secret", "response": "token", "remoteip": HOME}]


async def test_a_token_made_for_another_action_fails() -> None:
    siteverify = FakeSiteverify()
    assert not await passed_robot_check(siteverify, "robot-secret", "token", HOME, CALL)
    assert not await passed_robot_check(siteverify, "robot-secret", "call-token", HOME, VISIT)
    assert await passed_robot_check(siteverify, "robot-secret", "call-token", HOME, CALL)


@pytest.mark.parametrize(
    "answer",
    [
        {"success": False, "error-codes": ["timeout-or-duplicate"]},
        {"success": True, "hostname": "example.com", "action": "visit"},
        {"success": True, "action": "visit"},
        {"success": True, "hostname": "demo.brunostuger.com"},
        {"success": True, "hostname": "demo.brunostuger.com", "action": "Visit"},
        {"success": "true", "hostname": "demo.brunostuger.com", "action": "visit"},
        {},
    ],
)
async def test_anything_but_a_clear_yes_for_our_site_fails(answer: JsonObject) -> None:
    siteverify = FakeSiteverify(answer)
    assert not await passed_robot_check(siteverify, "robot-secret", "token", HOME, VISIT)


@pytest.mark.parametrize("token", ["", "x" * 2049])
async def test_a_missing_or_too_long_token_fails_without_asking(token: str) -> None:
    siteverify = FakeSiteverify()
    assert not await passed_robot_check(siteverify, "robot-secret", token, HOME, VISIT)
    assert siteverify.asked == []


@pytest.mark.parametrize("error", [HttpError(500, "down"), ConnectionError("dropped")])
async def test_siteverify_failing_is_not_the_visitors_fault(error: Exception) -> None:
    with pytest.raises(RobotCheckDownError):
        await passed_robot_check(FakeSiteverify(error=error), "robot-secret", "token", HOME, VISIT)


@pytest.mark.parametrize("code", sorted(turnstile.OUR_FAULT))
async def test_a_wrong_secret_or_a_cloudflare_problem_is_not_the_visitors_fault(
    code: str,
) -> None:
    siteverify = FakeSiteverify({"success": False, "error-codes": [code]})
    with pytest.raises(RobotCheckDownError):
        await passed_robot_check(siteverify, "robot-secret", "token", HOME, VISIT)


async def test_a_slow_siteverify_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turnstile, "VERIFY_SECONDS", 0.05)
    siteverify = FakeSiteverify()
    siteverify.pause = 5
    with pytest.raises(RobotCheckDownError):
        await passed_robot_check(siteverify, "robot-secret", "token", HOME, VISIT)

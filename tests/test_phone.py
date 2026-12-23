"""Tests for the phone line: Twilio's signature, the code on the keypad, and the hand-off to
ElevenLabs. The database is SQLite in memory running the app's real SQL (sqlite_d1.py), and
ElevenLabs is a fake (test_calls.py)."""

import asyncio
import logging
import re

import pytest

from sqlite_d1 import SqliteD1
from test_calls import FakeElevenLabs
from towdemo import budget, phone, visitors
from towdemo.calls import START_PROCEDURES, call_start_values, spoken_phone
from towdemo.database import D1Database
from towdemo.google import HttpError
from towdemo.phone import (
    PhoneCall,
    PhoneSetup,
    RegisterCallError,
    answer,
    ask_for_code,
    caller_number,
    hang_up,
    register_call,
    signed_by_twilio,
    take_code,
    try_number,
    twilio_signature,
)

pytestmark = pytest.mark.anyio

SECRET = "a-test-secret-of-twenty-plus-characters"
KEY = "sk_test_key_never_logged"
SETUP = PhoneSetup(SECRET, KEY, "agent_test")
CALLER = "+14245550100"
HOME = "203.0.113.7"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def same_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-21")


class Line:
    """One test's database and fake ElevenLabs, with shortcuts for codes and calls."""

    def __init__(self) -> None:
        self.sqlite = SqliteD1()
        self.database = D1Database(self.sqlite)
        self.elevenlabs = FakeElevenLabs()
        self.sids = 0

    async def code(self, address: str = HOME) -> tuple[str, str]:
        """A new visitor's working code, and the visitor."""
        visit = await visitors.open_visit(self.database, "", self.address(address), passed)
        code = await visitors.get_code(self.database, visit.visitor_id, self.address(address))
        assert code is not None
        return code.code, visit.visitor_id

    def address(self, address: str) -> str:
        return visitors.scramble_address(address, SECRET)

    def call(self, digits: str = "", caller: str = CALLER, sid: str = "") -> PhoneCall:
        if not sid:
            self.sids += 1
            sid = f"CA{self.sids:032d}"
        return PhoneCall(sid, caller, phone.DEMO_NUMBER, digits)

    async def type_code(self, digits: str, this_try: int = 1, **call: str) -> str:
        return await take_code(
            self.database, self.elevenlabs, SETUP, self.call(digits, **call), this_try
        )

    def calls(self) -> list[dict[str, object]]:
        rows = self.sqlite.connection.execute("SELECT * FROM demo_calls ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def sql(self, statement: str, *values: object) -> None:
        self.sqlite.connection.execute(statement, values)
        self.sqlite.connection.commit()


async def passed() -> bool:
    return True


def spoken(twiml: str) -> list[str]:
    """Every line Twilio would speak, in order."""
    return re.findall(r"<Say[^>]*>(.*?)</Say>", twiml)


# Twilio's signature


def test_the_signature_matches_twilios_own_example() -> None:
    # The worked example at https://www.twilio.com/docs/usage/security
    params = [
        ("Digits", "1234"),
        ("To", "+18005551212"),
        ("From", "+14158675310"),
        ("Caller", "+14158675310"),
        ("CallSid", "CA1234567890ABCDE"),
    ]
    url = "https://example.com/myapp.php?foo=1&bar=2"
    assert twilio_signature(url, params, "12345") == "L/OH5YylLD5NRKLltdqwSvS0BnU="


def test_only_the_right_token_url_and_fields_pass() -> None:
    url = "https://demo.brunostuger.com/twilio/voice"
    params = [("From", CALLER), ("CallSid", "CA1")]
    good = twilio_signature(url, params, "token")
    assert signed_by_twilio(url, params, "token", good)
    assert not signed_by_twilio(url, params, "another-token", good)
    assert not signed_by_twilio(url + "?try=2", params, "token", good)
    assert not signed_by_twilio(url, [("From", "+14245550199"), ("CallSid", "CA1")], "token", good)
    assert not signed_by_twilio(url, [*params, ("Digits", "1234")], "token", good)
    assert not signed_by_twilio(url, params, "token", "")


def test_the_order_of_the_fields_doesnt_change_the_signature() -> None:
    url = "https://demo.brunostuger.com/twilio/code?try=1"
    one = twilio_signature(url, [("b", "2"), ("a", "1"), ("a", "0")], "token")
    assert one == twilio_signature(url, [("a", "0"), ("a", "1"), ("b", "2")], "token")


# The caller


@pytest.mark.parametrize("raw", ["+14245550100", " +14245550100 ", "+447911123456"])
def test_a_whole_phone_number_is_a_caller(raw: str) -> None:
    assert caller_number(raw) == raw.strip()


@pytest.mark.parametrize(
    "raw",
    [
        "+266696687",  # ANONYMOUS
        "+17378742833",  # RESTRICTED
        "+86282452253",  # UNAVAILABLE
        "+2562533",  # BLOCKED
        "+8656696",  # UNKNOWN
        "+464",  # no caller id
        "anonymous",
        "",
        "client:joey",
        "sip:someone@example.com",
        "14245550100",
        "+1424555",
        "+0424555010000",
        "+1424555010012345",
    ],
)
def test_a_hidden_or_odd_number_is_no_caller(raw: str) -> None:
    assert caller_number(raw) is None


@pytest.mark.parametrize(("raw", "expected"), [("1", 1), ("2", 2), ("3", 3)])
def test_the_try_comes_from_the_web_address(raw: str, expected: int) -> None:
    assert try_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "0", "4", "-1", "1.5", "two", "01", " 1"])
def test_anything_odd_counts_as_the_last_try(raw: str) -> None:
    assert try_number(raw) == phone.TRIES_PER_CALL


def test_a_us_number_is_said_the_way_people_say_it() -> None:
    assert spoken_phone("+14245550100") == "(424) 555-0100"
    assert spoken_phone("+447911123456") == "+447911123456"


def test_a_phone_call_starts_with_the_callers_number() -> None:
    values = call_start_values(caller_number=CALLER)
    assert values["caller_phone"] == CALLER
    assert values["caller_phone_spoken"] == "(424) 555-0100"
    browser = call_start_values()
    assert browser["caller_phone"] == ""
    assert browser["caller_phone_spoken"].startswith("unknown: this is a browser call")
    # Everything else is the same for both kinds of call.
    different = {name for name in values if values[name] != browser[name]}
    assert different <= {"caller_phone", "caller_phone_spoken", "now_local"}


# Twilio's instructions


def test_hanging_up_says_the_line_then_ends_the_call() -> None:
    twiml = hang_up('Tom & Jerry say "<hi>"')
    assert twiml.startswith('<?xml version="1.0" encoding="UTF-8"?><Response>')
    assert spoken(twiml) == ['Tom &amp; Jerry say "&lt;hi&gt;"']
    assert twiml.endswith("<Hangup/></Response>")


def test_asking_for_the_code_waits_for_4_digits_and_names_the_next_try() -> None:
    twiml = ask_for_code(phone.TRY_AGAIN, 2)
    assert '<Gather input="dtmf" numDigits="4" timeout="8" method="POST"' in twiml
    assert 'action="/twilio/code?try=2"' in twiml
    assert spoken(twiml) == [phone.TRY_AGAIN, phone.NO_CODE]
    assert twiml.endswith("<Hangup/></Response>")


# ElevenLabs' register-call


async def test_registering_a_call_sends_its_opening_values_and_procedures() -> None:
    elevenlabs = FakeElevenLabs()
    values = call_start_values(caller_number=CALLER)
    registered = await register_call(elevenlabs, SETUP, CALLER, phone.DEMO_NUMBER, values)
    assert registered.conversation_id == "conv_phone00000000000000000000001"
    assert "<Connect>" in registered.twiml
    [(url, body, headers)] = elevenlabs.registered
    assert url == "https://api.elevenlabs.io/v1/convai/twilio/register-call"
    assert headers == {"xi-api-key": KEY}
    assert body == {
        "agent_id": "agent_test",
        "from_number": CALLER,
        "to_number": phone.DEMO_NUMBER,
        "direction": "inbound",
        "conversation_initiation_client_data": {
            "dynamic_variables": values,
            "start_procedure_ids": START_PROCEDURES,
        },
    }


@pytest.mark.parametrize(
    "twiml",
    [
        "",
        "<Response><Connect></Connect></Response>",  # no call id
        "<Response><Say>Hi</Say></Response>",  # no Connect
        '<Response><Connect><Stream url="wss://x"><Parameter name="conversation_id"'
        ' value="conv_abcd1234" /></Stream></Connect></Response><Response></Response>',
        '<Response><Connect><Stream url="wss://x"><Parameter name="conversation_id"'
        ' value="not-a-call-id" /></Stream></Connect></Response>',
        "<Response><Connect>" + "x" * 5000 + '<Parameter name="conversation_id"'
        ' value="conv_abcd1234" /></Connect></Response>',
    ],
)
async def test_an_answer_that_isnt_instructions_for_the_call_is_refused(twiml: str) -> None:
    with pytest.raises(RegisterCallError):
        await register_call(FakeElevenLabs(twiml=twiml), SETUP, CALLER, phone.DEMO_NUMBER, {})


@pytest.mark.parametrize("error", [HttpError(401, "bad key"), HttpError(429, "busy"), OSError()])
async def test_elevenlabs_refusing_is_logged_without_the_key_or_number(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING), pytest.raises(RegisterCallError):
        await register_call(FakeElevenLabs(error=error), SETUP, CALLER, phone.DEMO_NUMBER, {})
    assert caplog.records
    assert KEY not in caplog.text and "5550100" not in caplog.text


async def test_elevenlabs_too_slow_counts_as_not_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(phone, "REGISTER_SECONDS", 0.01)
    elevenlabs = FakeElevenLabs()
    elevenlabs.pause = 1
    with pytest.raises(RegisterCallError):
        await register_call(elevenlabs, SETUP, CALLER, phone.DEMO_NUMBER, {})


# A call comes in


async def test_a_caller_is_asked_for_the_code() -> None:
    line = Line()
    twiml = await answer(line.database, line.call(), SECRET)
    assert spoken(twiml)[0] == phone.WELCOME
    assert 'action="/twilio/code?try=1"' in twiml


async def test_a_number_out_of_tries_for_today_isnt_asked_for_a_code() -> None:
    line = Line()
    for _ in range(phone.TRIES_PER_CALLER):
        await line.type_code("0000")
    twiml = await answer(line.database, line.call(), SECRET)
    assert spoken(twiml) == [phone.TOO_MANY_TRIES]
    # Another number is still asked, and answering never counts a try.
    other = line.call(caller="+13105550147")
    for _ in range(3):
        assert "<Gather" in await answer(line.database, other, SECRET)
    key = visitors.scramble_phone("+13105550147", SECRET)
    assert await line.database.code_tries("2026-12-21", key) == 0


async def test_a_number_that_keeps_calling_gets_a_busy_signal() -> None:
    line = Line()
    for _ in range(phone.ANSWERS_PER_CALLER):
        assert "<Gather" in await answer(line.database, line.call(), SECRET)
    for _ in range(5):
        assert await answer(line.database, line.call(), SECRET) == phone.BUSY
    # Another number is still answered, and the refused calls took nothing from the day.
    assert "<Gather" in await answer(line.database, line.call(caller="+13105550147"), SECRET)
    used = await line.database.code_tries("2026-12-21", "answered all callers")
    assert used == phone.ANSWERS_PER_CALLER + 1


async def test_the_line_stops_picking_up_after_enough_calls_in_a_day() -> None:
    line = Line()
    for n in range(phone.ANSWERS_PER_DAY):
        caller = f"+1310555{n:04d}"
        assert "<Gather" in await answer(line.database, line.call(caller=caller), SECRET)
    assert await answer(line.database, line.call(), SECRET) == phone.BUSY


async def test_hidden_numbers_share_one_count() -> None:
    line = Line()
    for _ in range(phone.ANSWERS_PER_CALLER):
        twiml = await answer(line.database, line.call(caller="+266696687"), SECRET)
        assert spoken(twiml) == [phone.HIDDEN]
    assert await answer(line.database, line.call(caller="+7378742833"), SECRET) == phone.BUSY


def test_a_busy_signal_is_never_picked_up() -> None:
    # Twilio charges for any call it answers. Only <Reject> as the first word isn't one.
    assert phone.BUSY.split("<Response>")[1].startswith("<Reject")


async def test_when_the_line_is_resting_for_the_day_callers_hear_so_first() -> None:
    line = Line()
    line.sql(
        "INSERT INTO code_tries (day, caller, tries) VALUES ('2026-12-21', 'all callers', ?)",
        phone.TRIES_PER_DAY,
    )
    twiml = await answer(line.database, line.call(), SECRET)
    assert spoken(twiml) == [phone.LINE_RESTING]


async def test_a_hidden_number_is_told_how_to_try_the_demo_instead() -> None:
    line = Line()
    twiml = await answer(line.database, line.call(caller="+266696687"), SECRET)
    assert spoken(twiml) == [phone.HIDDEN]
    assert "<Gather" not in twiml


async def test_a_number_with_both_calls_used_today_isnt_asked_for_a_code() -> None:
    line = Line()
    for _ in range(visitors.LIMITS.per_visitor):
        code, _ = await line.code()
        assert "<Connect>" in await line.type_code(code)
    twiml = await answer(line.database, line.call(), SECRET)
    assert spoken(twiml) == [phone.NUMBER_USED_UP]


async def test_when_the_demo_is_full_for_the_day_the_caller_hears_so() -> None:
    line = Line()
    for n in range(visitors.LIMITS.per_day):
        line.sql(
            "INSERT INTO demo_calls (visitor_id, address_key, way, day, month)"
            " VALUES (?, 'a', 'browser', '2026-12-21', '2026-12')",
            f"visitor{n}",
        )
    twiml = await answer(line.database, line.call(), SECRET)
    assert spoken(twiml) == [phone.DEMO_FULL]


# The caller types a code


async def test_a_working_code_connects_the_call_for_the_codes_visitor() -> None:
    line = Line()
    code, visitor = await line.code()
    sid = "CA" + "7" * 32
    twiml = await line.type_code(code, sid=sid)
    assert spoken(twiml) == [f"Code {', '.join(code)}. Connecting you to BSV Towing now."]
    assert twiml.index("<Say") < twiml.index("<Connect>")
    assert 'value="conv_phone00000000000000000000001"' in twiml
    [call] = line.calls()
    assert call["visitor_id"] == visitor
    assert call["address_key"] == line.address(HOME)
    assert call["way"] == "phone"
    assert call["phone_key"] == visitors.scramble_phone(CALLER, SECRET)
    assert call["conversation_id"] == "conv_phone00000000000000000000001"
    assert call["call_sid"] == sid
    # The agent hears the number the call comes from.
    [(_, body, _)] = line.elevenlabs.registered
    values = body["conversation_initiation_client_data"]["dynamic_variables"]
    assert values["caller_phone"] == CALLER
    assert values["caller_phone_spoken"] == "(424) 555-0100"


async def test_the_raw_number_is_never_saved() -> None:
    line = Line()
    code, _ = await line.code()
    await line.type_code(code)
    dump = "\n".join(line.sqlite.connection.iterdump())
    assert "5550100" not in dump


async def test_a_code_works_once() -> None:
    line = Line()
    code, _ = await line.code()
    assert "<Connect>" in await line.type_code(code)
    twiml = await line.type_code(code, caller="+13105550147")
    assert spoken(twiml)[0] == phone.TRY_AGAIN
    assert len(line.calls()) == 1


async def test_a_wrong_code_gets_two_more_tries_then_goodbye() -> None:
    line = Line()
    first = await line.type_code("0000", 1)
    assert spoken(first)[0] == phone.TRY_AGAIN
    assert 'action="/twilio/code?try=2"' in first
    second = await line.type_code("0000", 2)
    assert 'action="/twilio/code?try=3"' in second
    third = await line.type_code("0000", 3)
    assert spoken(third) == [phone.WRONG_CODE]
    assert "<Gather" not in third
    assert line.calls() == []
    assert line.elevenlabs.registered == []


async def test_a_number_that_types_too_many_codes_in_a_day_is_stopped() -> None:
    line = Line()
    for _ in range(phone.TRIES_PER_CALLER):
        assert phone.TOO_MANY_TRIES not in spoken(await line.type_code("0000"))
    code, _ = await line.code()
    # Even the right code: the 10th code of the day isn't looked at, and stays unused.
    assert spoken(await line.type_code(code)) == [phone.TOO_MANY_TRIES]
    assert line.calls() == []
    assert spoken(await line.type_code(code, caller="+13105550147"))[0].startswith("Code")


async def test_all_callers_together_have_a_daily_limit_on_codes() -> None:
    line = Line()
    line.sql(
        "INSERT INTO code_tries (day, caller, tries) VALUES ('2026-12-21', 'all callers', ?)",
        phone.TRIES_PER_DAY,
    )
    code, _ = await line.code()
    assert spoken(await line.type_code(code)) == [phone.LINE_RESTING]
    assert line.calls() == []


async def test_codes_typed_at_the_same_moment_never_go_over_the_number_limit() -> None:
    line = Line()
    answers = await asyncio.gather(
        *(line.type_code("0000") for _ in range(phone.TRIES_PER_CALLER + 5))
    )
    stopped = [twiml for twiml in answers if phone.TOO_MANY_TRIES in spoken(twiml)]
    assert len(stopped) == 5


async def test_a_number_out_of_calls_doesnt_use_up_the_code() -> None:
    line = Line()
    for _ in range(visitors.LIMITS.per_visitor):
        code, _ = await line.code()
        await line.type_code(code)
    code, _ = await line.code(address="198.51.100.20")
    assert spoken(await line.type_code(code)) == [phone.NUMBER_USED_UP]
    # The code still works from another phone.
    assert "<Connect>" in await line.type_code(code, caller="+13105550147")


async def test_a_hidden_number_typing_a_code_is_turned_away() -> None:
    line = Line()
    code, _ = await line.code()
    assert spoken(await line.type_code(code, caller="anonymous")) == [phone.HIDDEN]
    assert line.calls() == []
    assert "<Connect>" in await line.type_code(code)


async def test_when_elevenlabs_doesnt_answer_no_call_is_counted() -> None:
    line = Line()
    code, _ = await line.code()
    line.elevenlabs.error = HttpError(503, "down")
    assert spoken(await line.type_code(code)) == [phone.CODE_NOT_ANSWERING]
    assert line.calls() == []
    # The code is used up, so the caller is told to get a new one: the old one won't work.
    line.elevenlabs.error = None
    assert spoken(await line.type_code(code))[0] == phone.TRY_AGAIN


async def test_a_code_whose_visitor_has_no_calls_left_connects_nobody() -> None:
    line = Line()
    code, visitor = await line.code()
    # The visitor used both their calls in the browser after getting the code.
    for n in range(visitors.LIMITS.per_visitor):
        assert await visitors.start_call(
            line.database, visitor, line.address(HOME), "browser", conversation_id=f"conv_web{n}"
        )
    twiml = await line.type_code(code)
    assert spoken(twiml) == [phone.NO_CALLS_LEFT]
    assert "<Connect>" not in twiml
    assert len(line.calls()) == visitors.LIMITS.per_visitor


async def test_the_same_phone_call_is_counted_once() -> None:
    line = Line()
    first, _ = await line.code()
    second, _ = await line.code(address="198.51.100.20")
    sid = "CA" + "5" * 32
    assert "<Connect>" in await line.type_code(first, sid=sid)
    # The same call can't start a second demo call (if Twilio's request came twice).
    assert spoken(await line.type_code(second, sid=sid)) == [phone.NO_CALLS_LEFT]
    assert len(line.calls()) == 1

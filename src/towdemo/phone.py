"""The demo's phone line: a caller types a visitor's 4-digit code, then talks to the agent.

How a phone call to (424) 367-1421 goes:

1. Twilio, the company that runs the number, asks /twilio/voice what to do with the call.
   We check that the request really comes from Twilio (its signature) and that the line
   hasn't been answered too often today: every answered call costs money, even one that
   never types a code. After that, callers get a busy signal, which is free. Then we check
   that the caller's number isn't hidden, and that it has a demo call and code tries left
   today (and the line isn't resting after too many wrong codes). Then the caller
   hears "Please type the 4-digit code" (a <Gather> that waits for 4 keypad digits).
2. Twilio sends the digits to /twilio/code. Every code typed is counted: 3 tries per call,
   9 per phone number and 300 for all callers each day, so nobody can guess codes by
   calling again and again.
3. A working code is used up (it works once). ElevenLabs registers the call with the
   agent ("register-call") and answers with instructions for Twilio: connect the call's
   sound to ElevenLabs. Its answer also names the call (its conversation id), so the call
   is written down under the visitor whose code it was, inside the daily limits, and
   their board can show the job they book. Then the caller hears their code read back
   (so someone who mistyped can hang up) and Twilio connects them to the agent.

Twilio's instructions are a small XML language, TwiML: <Say> speaks, <Gather> collects
keypad digits, <Hangup> ends the call, <Reject> never picks it up, <Connect> joins the call
to ElevenLabs.

Twilio signs every request with the auth token of the Twilio account that holds the
number. The demo number lives in its own Twilio sub-account, so that token can't reach
anything but the demo number.
"""

import asyncio
import base64
import hashlib
import hmac
import html
import logging
import re
from dataclasses import dataclass

from towdemo import budget, visitors
from towdemo.calls import CONVERSATION_ID, START_PROCEDURES, ElevenLabsHttp, call_start_values
from towdemo.database import Database
from towdemo.google import HttpError
from towdemo.jobs import COMPANY

logger = logging.getLogger(__name__)

PUBLIC_ORIGIN = "https://demo.brunostuger.com"
"""Where Twilio sends its requests. A signature covers the exact web address Twilio
used, so the check rebuilds it from this, never from the request's own Host header."""

DEMO_NUMBER = "+14243671421"
DEMO_NUMBER_SHOWN = "(424) 367-1421"

REGISTER_URL = "https://api.elevenlabs.io/v1/convai/twilio/register-call"
REGISTER_SECONDS = 5.0
"""The longest we wait for ElevenLabs. Twilio waits 15 seconds for our answer."""

LONGEST_BODY = 16_384
"""Twilio's requests are about 1 to 2 KB. Anything much bigger isn't one."""

LONGEST_TWIML = 4096
"""ElevenLabs' instructions are about 250 characters (measured in December 2026)."""

TRIES_PER_CALL = 3
TRIES_PER_CALLER = 9
"""Codes one phone number may type each day: three calls' worth of tries."""
TRIES_PER_DAY = 300
"""Codes all callers together may type each day. Few codes work at once out of 10,000 (4 for
each internet address, for 10 minutes), so this keeps a lucky guess unlikely, even from
callers who hide behind many different numbers (a caller's number can be faked).

The price, chosen on purpose: someone who types 300 wrong codes in a day (about 34
numbers at 9 each) closes the phone line until midnight. They'd still have spent a hundred
calls on it, the browser button keeps working, and a guessed code would start a call on a
stranger's allowance and put the guesser's job and score (which can quote them) on that
stranger's board."""
ALL_CALLERS = "all callers"

ANSWERS_PER_CALLER = 10
"""Calls from one phone number the line answers each day. Hidden numbers count as one."""
ANSWERS_PER_DAY = 100
"""Calls the line answers each day, from everyone together: about $1.50 at most, at 1.5 cents
for a call that never reaches the agent. Like the 300 codes, someone who uses them all up
closes the phone line until midnight, and the browser button keeps working."""
BUSY = '<?xml version="1.0" encoding="UTF-8"?><Response><Reject reason="busy"/></Response>'
"""A busy signal. Twilio only charges for calls that are picked up, and this one isn't
(https://www.twilio.com/docs/voice/twiml/reject)."""

VOICE = "Polly.Matthew-Neural"
"""The voice Twilio speaks our lines in (Amazon Polly, through Twilio)."""

HIDDEN_CALLERS = frozenset(
    {"7378742833", "17378742833", "2562533", "8656696", "266696687", "86282452253", "464"}
)
"""What Twilio sends as the caller's number when it's hidden or missing: RESTRICTED,
BLOCKED, UNKNOWN, ANONYMOUS, UNAVAILABLE and EMPTY, spelled on a phone keypad
(https://help.twilio.com/articles/223179988)."""

PHONE_NUMBER = re.compile(r"\+[1-9][0-9]{9,14}")
"""A whole phone number with its country code (at least 10 digits, like the agent's tools
want), the way Twilio writes it: "+14245550100"."""

CONVERSATION_PARAMETER = re.compile(
    rf'<Parameter name="conversation_id" value="({CONVERSATION_ID.pattern})"\s*/>'
)

SITE = "demo dot bruno stuger dot com"
"""The demo page's address, written so the voice says it clearly."""

WELCOME = f"Thanks for calling the {COMPANY} demo. Please type the 4-digit code from {SITE}."
NO_CODE = f"We didn't get a code. To try the demo, open {SITE}. Goodbye."
TRY_AGAIN = "That code didn't work. Please type the 4-digit code again."
WRONG_CODE = f"That code didn't work. Please get a new one at {SITE}. Goodbye."
HIDDEN = (
    "Your number is hidden, and the demo needs it to count calls. Please call again "
    f"without hiding your number, or use the Talk to the dispatcher button at {SITE}. Goodbye."
)
NUMBER_USED_UP = (
    f"This number has used its {visitors.LIMITS.per_visitor} demo calls for today. "
    f"Thanks for trying {COMPANY}. Goodbye."
)
DEMO_FULL = "The demo line has taken all its calls for today. Please try again tomorrow. Goodbye."
NO_CALLS_LEFT = f"That code has no demo calls left today. Thanks for trying {COMPANY}. Goodbye."
TOO_MANY_TRIES = "That's too many codes from this number today. Please try again tomorrow. Goodbye."
LINE_RESTING = (
    "The demo line has had too many wrong codes today. Please use the Talk to the "
    f"dispatcher button at {SITE} instead. Goodbye."
)
NOT_ANSWERING = (
    "Sorry, the demo line isn't answering right now. Please try again in a minute. Goodbye."
)
CODE_NOT_ANSWERING = (
    f"Sorry, the demo line isn't answering right now. Please get a new code at {SITE} "
    "and try again in a minute. Goodbye."
)
"""Once a code was typed, it may already be used up (it works once), so trying again
needs a new one (from /api/code)."""


@dataclass(frozen=True)
class PhoneCall:
    """What Twilio told us about the call, from a request whose signature checked out."""

    call_sid: str
    """Twilio's id for the call."""
    caller: str
    """The number the call comes from, as Twilio wrote it (its From)."""
    called: str
    """The number they dialed (its To)."""
    digits: str = ""
    """The keypad digits they typed (only on /twilio/code)."""


@dataclass(frozen=True)
class PhoneSetup:
    """The secrets a phone call needs."""

    hash_secret: str
    """Scrambles the caller's number before it's counted or saved (VISITOR_HASH_SECRET)."""
    api_key: str
    agent_id: str


@dataclass(frozen=True)
class RegisteredCall:
    twiml: str
    """ElevenLabs' instructions for Twilio: connect the call to the agent."""
    conversation_id: str


class RegisterCallError(Exception):
    """ElevenLabs didn't register the call: it didn't answer in time, refused, or answered
    something we don't understand."""


# Twilio's signature


def twilio_signature(url: str, params: list[tuple[str, str]], auth_token: str) -> str:
    """Twilio's signature for a request: the web address, then every form field's name and
    value sorted by name, signed with the auth token (HMAC-SHA1), in base64.
    https://www.twilio.com/docs/usage/webhooks/webhooks-security"""
    # Sorting the (name, value) pairs sorts by name, then by value, like Twilio does; a
    # pair sent twice counts once.
    text = url + "".join(name + value for name, value in sorted(set(params)))
    digest = hmac.new(auth_token.encode(), text.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def signed_by_twilio(
    url: str, params: list[tuple[str, str]], auth_token: str, signature: str
) -> bool:
    """True when the request's X-Twilio-Signature matches the one only Twilio can make."""
    expected = twilio_signature(url, params, auth_token)
    return hmac.compare_digest(expected.encode(), signature.encode())


# The caller


def caller_number(raw: str) -> str | None:
    """The caller's whole phone number, or None when it's hidden or isn't a phone number.

    A hidden number would be shared by every hidden caller, so their calls couldn't be
    counted one by one: hidden callers are asked to call without hiding it.
    """
    number = raw.strip()
    if not PHONE_NUMBER.fullmatch(number) or number[1:] in HIDDEN_CALLERS:
        return None
    return number


def try_number(raw: str) -> int:
    """Which try this code is, from the ?try= we put in the web address. Anything odd
    counts as the last try."""
    return int(raw) if raw in {str(n) for n in range(1, TRIES_PER_CALL + 1)} else TRIES_PER_CALL


# TwiML, Twilio's instructions


def _say(text: str) -> str:
    # Inside an XML element only &, < and > need escaping; quotes and apostrophes stay
    # as they are.
    return f'<Say voice="{VOICE}">{html.escape(text, quote=False)}</Say>'


def _response(inside: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{inside}</Response>'


def hang_up(text: str) -> str:
    """Say this, then end the call."""
    return _response(f"{_say(text)}<Hangup/>")


def ask_for_code(text: str, next_try: int) -> str:
    """Say this and wait for 4 keypad digits, sent to /twilio/code as try `next_try`. No
    digits within 8 seconds: say where to get a code, and end the call."""
    gather = (
        f'<Gather input="dtmf" numDigits="4" timeout="8" method="POST"'
        f' action="/twilio/code?try={next_try}">{_say(text)}</Gather>'
    )
    return _response(f"{gather}{_say(NO_CODE)}<Hangup/>")


def connect(code: str, registered: RegisteredCall) -> str:
    """ElevenLabs' instructions, with the code read back first, digit by digit."""
    read_back = _say(f"Code {', '.join(code)}. Connecting you to {COMPANY} now.")
    return registered.twiml.replace("<Response>", f"<Response>{read_back}", 1)


# ElevenLabs


async def register_call(
    http: ElevenLabsHttp,
    setup: PhoneSetup,
    caller: str,
    called: str,
    values: dict[str, str],
) -> RegisteredCall:
    """Registers a phone call with the demo agent: its opening values and the two booking
    procedures that start right away, like a browser call. ElevenLabs answers with
    TwiML that connects the call, and the call's id inside it.

    RegisterCallError when ElevenLabs can't be reached in time, refuses, or answers
    something that isn't that.
    """
    body = {
        "agent_id": setup.agent_id,
        "from_number": caller,
        "to_number": called,
        "direction": "inbound",
        "conversation_initiation_client_data": {
            "dynamic_variables": values,
            "start_procedure_ids": START_PROCEDURES,
        },
    }
    try:
        async with asyncio.timeout(REGISTER_SECONDS):
            twiml = await http.post_text(REGISTER_URL, body, headers={"xi-api-key": setup.api_key})
    except Exception as error:
        # Only the kind of error and its status are logged, never the request: it carried
        # our key and the caller's number.
        status = error.status if isinstance(error, HttpError) else "-"
        logger.warning("ElevenLabs' register-call failed: %s %s", type(error).__name__, status)
        raise RegisterCallError from error
    found = CONVERSATION_PARAMETER.search(twiml)
    if (
        len(twiml) > LONGEST_TWIML
        or twiml.count("<Response>") != 1
        or "<Connect>" not in twiml
        or found is None
    ):
        size = len(twiml)
        logger.error("ElevenLabs' register-call answered something unexpected (%d long)", size)
        raise RegisterCallError("ElevenLabs answered without instructions for the call")
    return RegisteredCall(twiml, found.group(1))


# The two steps of a call


async def answer(database: Database, call: PhoneCall, hash_secret: str) -> str:
    """A call comes in: ask for the code, or say plainly why this call can't try the demo."""
    number = caller_number(call.caller)
    phone_key = visitors.scramble_phone(number, hash_secret) if number else "hidden callers"
    day = budget.los_angeles_day()
    # The caller first: someone who keeps calling never uses up the day for the others.
    if not (
        await database.count_code_try(day, f"answered {phone_key}", ANSWERS_PER_CALLER)
        and await database.count_code_try(day, f"answered {ALL_CALLERS}", ANSWERS_PER_DAY)
    ):
        logger.warning("Phone call %s: not picked up, too many calls today", call.call_sid)
        return BUSY
    if number is None:
        return hang_up(HIDDEN)
    # Codes are only looked at here, not counted: that happens when one is typed (take_code).
    if await database.code_tries(day, phone_key) >= TRIES_PER_CALLER:
        return hang_up(TOO_MANY_TRIES)
    if await database.code_tries(day, ALL_CALLERS) >= TRIES_PER_DAY:
        return hang_up(LINE_RESTING)
    left = await visitors.phone_calls_left(database, phone_key)
    if left.demo == 0:
        return hang_up(DEMO_FULL)
    if left.yours == 0:
        return hang_up(NUMBER_USED_UP)
    return ask_for_code(WELCOME, 1)


async def take_code(
    database: Database,
    http: ElevenLabsHttp,
    setup: PhoneSetup,
    call: PhoneCall,
    this_try: int,
) -> str:
    """The caller typed a code: connect them to the agent, ask again, or say goodbye."""
    number = caller_number(call.caller)
    if number is None:
        return hang_up(HIDDEN)
    phone_key = visitors.scramble_phone(number, setup.hash_secret)
    day = budget.los_angeles_day()
    if not await database.count_code_try(day, phone_key, TRIES_PER_CALLER):
        return hang_up(TOO_MANY_TRIES)
    if not await database.count_code_try(day, ALL_CALLERS, TRIES_PER_DAY):
        return hang_up(LINE_RESTING)

    # Checked before the code is used up, so a code isn't wasted on a number with no calls.
    left = await visitors.phone_calls_left(database, phone_key)
    if left.demo == 0:
        return hang_up(DEMO_FULL)
    if left.yours == 0:
        return hang_up(NUMBER_USED_UP)

    owner = await visitors.use_code(database, call.digits)
    if owner is None:
        logger.info("Phone call %s: a code that doesn't work (try %d)", call.call_sid, this_try)
        if this_try < TRIES_PER_CALL:
            return ask_for_code(TRY_AGAIN, this_try + 1)
        return hang_up(WRONG_CODE)

    try:
        registered = await register_call(
            http, setup, number, call.called or DEMO_NUMBER, call_start_values(caller_number=number)
        )
    except RegisterCallError:
        return hang_up(CODE_NOT_ANSWERING)

    started = await visitors.start_call(
        database,
        owner.visitor_id,
        owner.address_key,
        "phone",
        conversation_id=registered.conversation_id,
        phone_key=phone_key,
        call_sid=call.call_sid,
        code=call.digits,
    )
    if not started:
        # A limit filled up since the check above, or the code's visitor has no calls left.
        # ElevenLabs' registered call is never connected, so it never starts.
        logger.info("Phone call %s: the code worked, but no call is left", call.call_sid)
        return hang_up(NO_CALLS_LEFT)
    logger.info("Phone call %s: connected as %s", call.call_sid, registered.conversation_id)
    return connect(call.digits, registered)

"""The demo's front door: who a visitor is, how many calls they have left, and phone codes.

Every demo call costs real money, so the demo has limits:

- Each visitor may start 2 calls a day, and the whole demo 20 a day.
- The whole demo may use 300 call minutes a month. A call counts as 5 minutes, the
  longest it can last, until its real length is known.

A visitor is recognized three ways, and every way must still have room: the ticket in
their browser's cookie (2 a day), the number they call from on the phone (2 a day), and
their internet address (4 a day). The address gets more because an office or a phone
network can put many people behind one address. From one address, clearing cookies
still gives no one more than 4 calls a day.

Internet addresses and phone numbers are never saved. They're scrambled with the
server's secret first (a keyed hash, HMAC-SHA256), so the database only holds a
stand-in that can't be turned back into the real address or number without that secret.

A day is the date in Los Angeles, the same day the Google budget uses.
"""

import hashlib
import hmac
import ipaddress
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from towdemo import budget
from towdemo.database import CallCounts, CallLimits, CodeOwner, Database, LiveCode, NewCall

LIMITS = CallLimits(
    per_visitor=2, per_address=4, per_day=20, minutes_per_month=300, minutes_per_call=5
)

VISITOR_DAYS = 30
"""How long a visitor's ticket lasts. Demo data is kept 30 days too."""

CODE_MINUTES = 10
"""How long a phone code works."""

CODE_FRESH_SECONDS = 120
"""A code with less time left than this isn't handed out again: the visitor gets a new
one, so nobody starts dialing a code that stops working before they've typed it."""

CODE_TRIES = 5
"""How many random codes to try before giving up (a code's digits are never shared by two
working codes, so a new code can hit digits already in use)."""

COOKIE = "__Host-visitor"
"""The cookie's name. Browsers only accept a "__Host-" cookie from this exact site, sent
over HTTPS, for the whole site, so another site or subdomain can't set or change it."""

MIN_SECRET = 20
"""The shortest secret the server accepts for scrambling addresses and numbers."""

TICKET = re.compile(r"[A-Za-z0-9_-]{43}")
"""What a ticket looks like: 32 random bytes, written in 43 web-safe characters."""

CODE = re.compile(r"[0-9]{4}")


@dataclass(frozen=True)
class CallsLeft:
    yours: int
    """Calls this visitor can still start today."""
    demo: int
    """Calls the whole demo can still take today, counting this month's minutes too."""


@dataclass(frozen=True)
class Visit:
    visitor_id: str
    new_ticket: str | None
    """A new ticket for the browser's cookie, or None when their ticket still works."""
    left: CallsLeft


@dataclass(frozen=True)
class CallStart:
    started: bool
    """True when the call is written down (or already was, for this visitor). False when a
    limit is reached, or when the conversation_id is already written down for someone else."""
    left: CallsLeft
    """Calls left after this one."""


class RobotCheckFailedError(Exception):
    """A new visitor didn't pass the robot check (Turnstile)."""


def new_ticket() -> str:
    """A new random ticket for a visitor's cookie."""
    return secrets.token_urlsafe(32)


def visitor_id(ticket: str) -> str | None:
    """The visitor's id: the SHA-256 fingerprint of their ticket. None if it isn't a ticket.

    Only the fingerprint is saved, so the database can't be used to make working tickets.
    """
    if not TICKET.fullmatch(ticket):
        return None
    return _fingerprint(ticket)


def _fingerprint(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def scramble_address(address: str, secret: str) -> str:
    """The address key: the scrambled stand-in for a visitor's internet address.
    ValueError if it isn't an internet address.

    A home internet line gets at least a whole block of IPv6 addresses (a /64) and can
    switch between them at will, so a /64 block counts as one address.
    """
    ip = ipaddress.ip_address(address.strip())
    if isinstance(ip, ipaddress.IPv6Address):
        text = str(ip.ipv4_mapped or ipaddress.ip_network(f"{ip}/64", strict=False))
    else:
        text = str(ip)
    return _scrambled(secret, "address", text)


def scramble_phone(number: str, secret: str) -> str:
    """The phone key: the scrambled stand-in for the number a caller dials from.
    Only its digits count, so "+1 (424) 555-0100" and "+14245550100" are the same number.
    ValueError if it has no digits.
    """
    digits = "".join(character for character in number if "0" <= character <= "9")
    if not digits:
        raise ValueError("No phone number")
    return _scrambled(secret, "phone", digits)


def _scrambled(secret: str, kind: str, value: str) -> str:
    if len(secret) < MIN_SECRET:
        raise ValueError("The scrambling secret is missing or too short")
    return hmac.new(secret.encode(), f"{kind}|{value}".encode(), hashlib.sha256).hexdigest()


def _left(counts: CallCounts) -> CallsLeft:
    """The same rules as the database's start_call, worked out for the page to show."""
    minutes_left = LIMITS.minutes_per_month - counts.month_minutes
    demo = max(0, min(LIMITS.per_day - counts.today, minutes_left // LIMITS.minutes_per_call))
    yours = min(
        LIMITS.per_visitor - max(counts.by_ticket, counts.by_phone),
        LIMITS.per_address - counts.by_address,
        demo,
    )
    return CallsLeft(yours=max(0, yours), demo=demo)


async def calls_left(
    database: Database, visitor: str, address_key: str, phone_key: str = ""
) -> CallsLeft:
    """How many calls this visitor, and the whole demo, can still start today."""
    day = budget.los_angeles_day()
    counts = await database.count_calls(
        day, day[:7], visitor, address_key, phone_key, LIMITS.minutes_per_call
    )
    return _left(counts)


async def open_visit(
    database: Database,
    ticket: str,
    address_key: str,
    passed_robot_check: Callable[[], Awaitable[bool]],
) -> Visit:
    """Who this visitor is, and how many calls they have left.

    A ticket that still works is kept. Anyone else gets a new ticket, but only after the
    robot check passes (RobotCheckFailedError otherwise). The robot check only runs when
    it's needed: each check is a request to Cloudflare.
    """
    known = visitor_id(ticket)
    fresh: str | None = None
    if known is None or not await database.visitor_known(known, VISITOR_DAYS):
        if not await passed_robot_check():
            raise RobotCheckFailedError
        fresh = new_ticket()
        known = _fingerprint(fresh)
        await database.add_visitor(known)
    return Visit(known, fresh, await calls_left(database, known, address_key))


async def start_call(
    database: Database,
    visitor: str,
    address_key: str,
    way: Literal["browser", "phone"],
    conversation_id: str = "",
    phone_key: str = "",
) -> CallStart:
    """Writes a demo call down if the limits still have room for it.

    The same conversation_id is written once: asking again for a call already written
    down for this visitor says it started, and counts nothing more. So the conversation_id
    must come from ElevenLabs' own answer, never from the browser, or a visitor with no
    calls left could send an old id and start another call.
    """
    day = budget.los_angeles_day()
    call = NewCall(visitor, address_key, phone_key, way, day, day[:7], conversation_id)
    started = await database.start_call(call, LIMITS)
    if not started and conversation_id:
        started = await database.call_counted(conversation_id, visitor)
    return CallStart(started, await calls_left(database, visitor, address_key, phone_key))


async def get_code(database: Database, visitor: str, address_key: str) -> LiveCode | None:
    """The visitor's phone code: the one that still works, or a new one.

    None when they have no calls left today, so nobody holds a code that can't start a call.
    RuntimeError in the very unlikely case that no free code turns up after a few tries.
    """
    if (await calls_left(database, visitor, address_key)).yours == 0:
        return None
    for _ in range(CODE_TRIES):
        live = await database.live_code(visitor, CODE_FRESH_SECONDS)
        if live:
            return live
        code = f"{secrets.randbelow(10_000):04d}"
        if await database.add_code(code, visitor, address_key, CODE_MINUTES, CODE_FRESH_SECONDS):
            return LiveCode(code, CODE_MINUTES * 60)
    raise RuntimeError("No free phone code after several tries")


async def use_code(database: Database, code: str) -> CodeOwner | None:
    """Uses up a phone code and says whose it is. None if it isn't a working code."""
    if not CODE.fullmatch(code):
        return None
    return await database.use_code(code)

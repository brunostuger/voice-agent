"""Starting a call: ElevenLabs' pass for a browser call, and every call's opening values.

The demo page never holds an ElevenLabs key. When a visitor presses "Talk to the
dispatcher", the server asks ElevenLabs for a conversation token: a pass for one call
with the demo agent, which runs out after 15 minutes. ElevenLabs' answer also names the
call (its conversation id) before the call begins, so the server can count the call
against the visitor's limits under ElevenLabs' own id, never one the browser made up.

The agent only takes calls that bring a pass like this (its "authentication" setting is
on), so knowing the agent's id isn't enough to call it and skip the limits.

Every call starts with the same values (the agent's {{dynamic variables}}): the company,
the dispatcher's name, the services, the time in Los Angeles, the number a phone call
comes from (a browser call has none), and so on. The server decides them. For a browser
call the page hands them to ElevenLabs, along with the agent's two booking procedures to
start right away ("Quote and book" never starts by itself in the middle of a call); a
phone call gets them from the server itself (see phone.py). The page runs in the
visitor's browser, so a visitor could change these values for their own browser call.
Prices, places and bookings are checked by the agent's tools on the server, whatever the
agent was told. The server also keeps a fingerprint of the values it gave, so the review
after the call can tell when they were changed (see call_record.py).
"""

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from towdemo.budget import LOS_ANGELES
from towdemo.google import HttpError, JsonObject
from towdemo.jobs import COMPANY
from towdemo.pricing import PriceList
from towdemo.quotes import ETA, FUEL_GALLONS

logger = logging.getLogger(__name__)

TOKEN_URL = "https://api.elevenlabs.io/v1/convai/conversation/token"
TOKEN_SECONDS = 5.0
"""The longest we wait for ElevenLabs' answer."""

CONVERSATION_ID = re.compile(r"conv_[A-Za-z0-9]{4,64}")
"""What ElevenLabs' call ids look like (the agent's tools accept the same)."""

LONGEST_TOKEN = 4096
"""Anything longer isn't a pass we'd hand to a browser. A real one is about 1,000
characters (measured in December 2026) and works for 15 minutes."""

AGENT_NAME = "Daniel"
"""The dispatcher's name on the demo line."""

COLLECT_JOB_DETAILS = "agtprc_0001m8yje9yde5hbhx5424j8q1n1"
QUOTE_AND_BOOK = "agtprc_4201m8yje9ycf1d9p3d0vybk3tx6"
START_PROCEDURES = [COLLECT_JOB_DETAILS, QUOTE_AND_BOOK]
"""The agent's procedures that start with every call (ElevenLabs takes at most 5)."""


class CallTokenError(Exception):
    """ElevenLabs didn't give a usable pass: it didn't answer in time, refused, or answered
    something we don't understand."""


@dataclass(frozen=True)
class CallToken:
    token: str
    """The pass the browser starts the call with."""
    conversation_id: str
    """ElevenLabs' id for the call it's about to start."""


class ElevenLabsHttp(Protocol):
    """What the server needs from the web client to reach ElevenLabs: a GET for a browser
    call's pass (get_call_token), and a POST that answers with text for a phone call's
    instructions to Twilio (phone.register_call). Our key goes in a header."""

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject: ...

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str: ...


async def get_call_token(http: ElevenLabsHttp, api_key: str, agent_id: str) -> CallToken:
    """A pass for one browser call with the demo agent, and that call's id.

    CallTokenError when ElevenLabs can't be reached in time, refuses (a wrong key, a key
    without permission, too many requests) or answers without a pass and an id.
    """
    try:
        async with asyncio.timeout(TOKEN_SECONDS):
            answer = await http.get_json(
                TOKEN_URL, {"agent_id": agent_id}, headers={"xi-api-key": api_key}
            )
    except Exception as error:
        # A dropped connection on Cloudflare is a JavaScript error, so every kind counts here.
        # Only the kind of error and its status are logged, never the request: it carried our key.
        status = error.status if isinstance(error, HttpError) else "-"
        logger.warning("ElevenLabs' call token failed: %s %s", type(error).__name__, status)
        raise CallTokenError from error
    token, conversation_id = answer.get("token"), answer.get("conversation_id")
    if not (isinstance(token, str) and 0 < len(token) <= LONGEST_TOKEN):
        # Only the shape is logged: the token itself starts a call.
        size = len(token) if isinstance(token, str) else type(token).__name__
        logger.error("ElevenLabs answered without a usable call token (%s)", size)
        raise CallTokenError("ElevenLabs answered without a call token")
    if not (isinstance(conversation_id, str) and CONVERSATION_ID.fullmatch(conversation_id)):
        size = len(conversation_id) if isinstance(conversation_id, str) else "none"
        logger.error("ElevenLabs answered with a call id we don't recognize (length %s)", size)
        raise CallTokenError("ElevenLabs answered without a call id")
    return CallToken(token, conversation_id)


SERVICES = (
    "Tow: handled by YOU (the AI); Accident: handled by YOU (the AI); "
    "Winch Out: handled by YOU (the AI); Tire Service: handled by YOU (the AI); "
    "Fuel Delivery: handled by YOU (the AI); Lock-Out: handled by YOU (the AI); "
    "Jump Start: handled by YOU (the AI); "
    "Private property tow: handled by a PERSON (a colleague calls back)"
)

NO_CALLER_NUMBER = (
    "unknown: this is a browser call, so there's no number it's calling from. When you "
    'need their number, ask "What\'s the best number to reach you?" and never whether the '
    "number they're calling from is the best one."
)
"""What the agent hears for "the caller is calling from" on a browser call. Its booking
steps ask "Is the number you're calling from the best one?" unless this says "unknown",
and in a test call it asked that anyway, so the value says why and what to ask instead.
save_call_details won't book without a number either way."""

PRIVATE_PROPERTY = (
    "a PERSON at this company handles private property tows, but only once the caller has "
    "told you the car is actually on their property (pulled into their driveway, in their "
    "own lot): until they've told you whether it's in their driveway or out on the street, "
    "never hand it off (ask that first). Once they have: transfers are off on this line, so "
    "one short call-back line with no tool, then finish the call kindly (see Transfers). "
    "Pick one, and vary it: \"Gotcha, so it's on your property. My colleague will give you "
    "a call back to set that up.\" / \"Okay, since it's on your property, I'll have my "
    'colleague call you back." / "Got it, it\'s on your property. My colleague will call '
    'you right back to take care of it."'
)

SERVICE_AREA_ANSWER = (
    'pick one, and vary it: "We cover all of Los Angeles County." / "Our trucks cover all '
    'of LA County." / "We\'re all over Los Angeles County." If they ask whether you come '
    "out to a certain place, never guess from its name: ask where the car is and look it "
    "up with find_place, which tells you."
)

SPECIAL_VEHICLES = (
    "Motorcycles, scooters, mopeds, dirt bikes and trikes (anything on 2 or 3 wheels): yes, "
    "priced as a motorcycle tow; only ask what it is and the color, never the year, make or "
    'model (vehicle_type "motorcycle"). UTVs, ATVs and golf carts: we don\'t tow those right '
    "now. RVs, motorhomes and campers: we don't tow those right now. Trailers: we don't tow "
    "those right now. Shipping and storage containers: we don't tow those right now."
)

TOWING_CAPACITY = (
    "Our regular tow trucks take cars, SUVs, vans, motorcycles and regular pickups. Heavier "
    "work trucks, like box trucks, buses and semis: yes, with a bigger tow truck, and a PERSON "
    "(our heavy-duty dispatcher) calls back with that price. So never turn one down: take the "
    "pickup, the drop-off and the vehicle like for any tow, then use get_quote with "
    "weight_class 3, which tells you what to say."
)
"""What the agent answers about size. It has to agree with get_quote, which passes a heavier
truck to a person (too_heavy in quotes.py). Big pickups aren't in it: get_quote asks about
those itself, and prices the regular ones."""


def values_fingerprint(values: dict[str, Any]) -> str:
    """A short fingerprint of a call's opening values: the same values always give the same
    one, and changing any of them gives another."""
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def spoken_phone(number: str) -> str:
    """A phone number the way people say it: "+14245550100" becomes "(424) 555-0100".
    Numbers from outside the US and Canada stay as they are."""
    if re.fullmatch(r"\+1[2-9][0-9]{9}", number):
        return f"({number[2:5]}) {number[5:8]}-{number[8:]}"
    return number


def call_start_values(now: datetime | None = None, caller_number: str = "") -> dict[str, str]:
    """The 24 values a call starts with. The agent's prompt reads them as {{name}}; a call
    that's missing one doesn't start.

    A browser call has no number it comes from, so the agent hears that and asks for one
    when it needs it. A phone call (caller_number, like "+14245550100") hears the number,
    so the agent can ask whether it's the best one to reach them. The private-property
    lines promise no call-back "on this number" on either kind of call.

    The time is the real time in Los Angeles. The arrival time, fuel and storage match
    what get_quote says, so the agent and the prices never disagree.
    """
    local = (now or datetime.now(LOS_ANGELES)).astimezone(LOS_ANGELES)
    hour = local.strftime("%I").lstrip("0")
    return {
        "active_bookings": "none",
        "agent_name": AGENT_NAME,
        "caller_phone": caller_number,
        "caller_phone_spoken": spoken_phone(caller_number) if caller_number else NO_CALLER_NUMBER,
        "company_name": COMPANY,
        "discount_rule": "go straight to the discount (A).",
        "eta": ETA,
        "fuel_gallons": str(FUEL_GALLONS),
        "last_quote": "none",
        "location_answer": "We have tow trucks all over Los Angeles County.",
        "location_page_spoken": "demo dot brunostuger dot com",
        "now_local": f"{local:%A, %B} {local.day}, {local.year}, {hour}:{local:%M %p}",
        "payment_methods": "Card, Cash, Apple Pay, Google Pay",
        "private_property": PRIVATE_PROPERTY,
        "service_area_answer": SERVICE_AREA_ANSWER,
        "services": SERVICES,
        "special_vehicles": SPECIAL_VEHICLES,
        "storage_per_day": str(PriceList().storage_per_day // 100),
        "supply_spare_tires": "no",
        "timezone": "America/Los_Angeles",
        "towing_capacity": TOWING_CAPACITY,
        "transfer_available": "no",
        "transfer_phone": "",
        "website_spoken": "demo dot brunostuger dot com",
    }

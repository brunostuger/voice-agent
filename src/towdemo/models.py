"""The shapes of the data coming in and going out (Pydantic).

Pydantic checks every request against these shapes, so the rest of the code
can trust what it gets.
"""

import math
import re
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    StringConstraints,
    TypeAdapter,
)


class Health(BaseModel):
    status: Literal["ok"]
    python: str
    database: Literal["ok"]


class Received(BaseModel):
    status: Literal["received"] = "received"


class AfterCallData(BaseModel):
    agent_id: str
    conversation_id: str


class AfterCallEvent(BaseModel):
    """ElevenLabs' report after a call. Only the fields we use; the rest is ignored."""

    type: str
    event_timestamp: int
    data: AfterCallData


class FoundPlace(BaseModel):
    """One place in find_place's answer. get_quote and save_call_details reuse these values."""

    name: str
    address: str
    lat: float
    lng: float
    say_as: str | None = None
    how_far_from_the_car: str | None = None


class FindPlaceAnswer(BaseModel):
    """What find_place answers. `message_for_agent` tells the agent what to say next.

    Fields that don't apply are left out of the answer (see `exclude_none` in app.py).
    """

    ok: bool
    found: int
    message_for_agent: str
    places: list[FoundPlace] | None = None
    say_as: str | dict[str, str] | None = None
    cross_say: str | None = None
    both: bool | None = None
    pickup: FoundPlace | None = None
    dropoff: FoundPlace | None = None
    dropoff_places: list[FoundPlace] | None = None
    name_differs: bool | None = None
    out_of_area: bool | None = None
    out_of_service_area: bool | None = None
    vague: Literal["city", "street"] | None = None
    covered: bool | None = None
    lookup_down: bool | None = None
    slow: bool | None = None
    limit_reached: Literal["call", "day"] | None = None
    """The Google budget is spent, for this call or for the whole demo today (budget.py)."""


def _number_or_none(value: object) -> object:
    """The agent sometimes sends "", "unknown" or 0 for a number it doesn't have yet.

    Those become None (not known), so the tool asks for it instead of failing.
    So do "not a number" and infinity, which no real place or count can be.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, int) and abs(value) > 2**53:
        return None  # bigger than any real number here, and too big to be a float
    if isinstance(value, int | float):
        return value if value != 0 else None
    return None


def _whole_or_none(value: object) -> object:
    """Like _number_or_none, for counts: a number with a fraction (2.5) counts as not known."""
    number = _number_or_none(value)
    if isinstance(number, float):
        number = int(number) if number.is_integer() else None
    if isinstance(number, int) and abs(number) > 2**53:
        return None
    return number


def _text(value: object) -> str:
    """Free text, at most 300 characters. A number becomes text; true or false is not text.
    Broken characters (a lone half of an emoji) are dropped: the answer couldn't be sent."""
    if value is None or isinstance(value, bool):
        return ""
    return re.sub(r"[\ud800-\udfff]", "", str(value))[:300]


# Every short answer is compared the same way, through _plain: "No.", "no " and "NO" are one answer.
YES = {"yes", "y", "true", "1"}
NO = {"no", "n", "false", "0"}
NOT_SAID = {"", "unknown", "none", "null", "n/a", "na", "undefined", "nil", "-", "nothing"}
"""Words the agent uses for "nothing here"."""


def _plain(value: object) -> str:
    """A short answer, written one way: lowercase, with no spaces or end punctuation around it."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return _text(value).strip().lower().rstrip(".!? ")


def _bool_or_none(value: object) -> object:
    """Yes or no. Anything else ("unknown", "maybe") counts as not known."""
    if isinstance(value, bool) or value is None:
        return value
    said = _plain(value)
    return True if said in YES else False if said in NO else None


def _said(value: object) -> str:
    """A short answer like "yes", "no" or "unknown", written one way."""
    said = _plain(value)
    return "yes" if said in YES else "no" if said in NO else said


def _answer(value: object) -> str:
    """Any real answer, even "no". A placeholder like "unknown" means nothing was answered."""
    said = _said(value)
    return "" if said in NOT_SAID else said


def _change(value: object) -> str:
    """Which booking to change. A placeholder, a "no" or "no change" means there is none."""
    said = _plain(value)
    return "" if said in NOT_SAID or said in NO or said == "no change" else said


def _call_id(value: object) -> str:
    """The call's id from ElevenLabs: "conv_" and then letters and digits. Anything else
    (a placeholder like "unknown" or "undefined") counts as no id: then nothing is saved,
    so two calls never share one saved price or one discount."""
    said = "" if value is None else str(value).strip()
    return said if re.fullmatch(r"conv_[A-Za-z0-9]{4,64}", said) else ""


MAX_JOBS = 9
"""The most jobs one call can price. Any other job number counts as not known (job 1)."""


def _job_or_none(job: int | None) -> int | None:
    return job if job is not None and 1 <= job <= MAX_JOBS else None


MaybeNumber = Annotated[float | None, BeforeValidator(_number_or_none)]
MaybeWhole = Annotated[int | None, BeforeValidator(_whole_or_none)]
MaybeJob = Annotated[int | None, BeforeValidator(_whole_or_none), AfterValidator(_job_or_none)]
MaybeBool = Annotated[bool | None, BeforeValidator(_bool_or_none)]
Said = Annotated[str, BeforeValidator(_said)]
Text = Annotated[str, BeforeValidator(_text)]
"""Free text from the agent, at most 300 characters (a year said as 2015 becomes "2015")."""
Answer = Annotated[str, BeforeValidator(_answer)]
Change = Annotated[str, BeforeValidator(_change)]
CallId = Annotated[str, BeforeValidator(_call_id)]


class FindPlaceRequest(BaseModel):
    """What the agent sends to find_place. Same fields as the agent's tool settings.

    Only `role` and `query` are required, like in the tool settings. A new required
    field here would make every lookup fail until the tool settings change too.
    Numbers and yes/no answers the agent doesn't have ("unknown", "") count as not known,
    as in get_quote.
    """

    role: Literal["pickup", "stop", "dropoff"]
    query: Text
    conversation_id: CallId = ""
    caller_phone: Text = ""
    cross_streets: MaybeBool = False
    dropoff_query: Text = ""
    near_lat: MaybeNumber = None
    near_lng: MaybeNumber = None
    nearest: MaybeBool = False


Reason = Literal[
    "Tow", "Accident", "Winch Out", "Tire Service", "Fuel Delivery", "Lock-Out", "Jump Start"
]


class Stop(BaseModel):
    address: Text = ""
    lat: MaybeNumber = None
    lng: MaybeNumber = None


MAX_STOPS = 5
"""The most stops on the way that a tow can have. Any more are left out."""


def _first_stops(stops: list[Stop] | None) -> list[Stop] | None:
    return stops[:MAX_STOPS] if stops else stops


NO_STOPS = {"none", "no", "no stops", "nothing"}


def _stop_list(value: object) -> object:
    """Only stops written as objects count. A list, even an empty one, says what the stops
    are now, and "none" means there are none. Anything else counts as not said."""
    if isinstance(value, str) and _plain(value) in NO_STOPS:
        return []
    if not isinstance(value, list):
        return None
    return [stop for stop in value if isinstance(stop, dict)]


class GetQuoteRequest(BaseModel):
    """What the agent sends to get_quote. Same fields as the agent's tool settings.

    Only `reason` and the pickup are required, like in the tool settings. Everything
    else may be missing: then get_quote says what to ask next. Numbers and yes/no
    answers the agent doesn't have yet ("unknown", "", 0) count as not known.
    """

    reason: Reason
    pickup_address: Text
    pickup_lat: MaybeNumber
    pickup_lng: MaybeNumber
    conversation_id: CallId = ""
    caller_phone: Text = ""
    dropoff_address: Text = ""
    dropoff_lat: MaybeNumber = None
    dropoff_lng: MaybeNumber = None
    stops: Annotated[list[Stop] | None, AfterValidator(_first_stops)] = None
    vehicle_year: Text = ""
    vehicle_make: Text = ""
    vehicle_model: Text = ""
    vehicle_color: Text = ""
    vehicle_said: Text = ""
    make_confirmed: MaybeBool = None
    vehicle_type: Text = ""
    length_ft: MaybeNumber = None
    weight_class: MaybeWhole = None
    is_loaded: MaybeBool = None
    drivable: Said = ""
    vehicle_issue: Said = ""
    issue_said: Text = ""
    goes_into_neutral: Said = ""
    accident: MaybeBool = None
    full_coverage: MaybeBool = None
    crash_long_ago: MaybeBool = None
    own_dropoff_anyway: MaybeBool = None
    needs_winching: MaybeBool = None
    has_usable_spare: MaybeBool = None
    storage_days: MaybeWhole = None
    dropoff_is_our_yard: MaybeBool = None
    scheduled_at: Text = ""
    what_if: MaybeBool = None
    job: MaybeJob = None
    change_of: Change = ""
    said_so_far: Text = ""


class Insurance(BaseModel):
    customer_pays: int = 0
    bill_insurance: int


class GetQuoteAnswer(BaseModel):
    """What get_quote answers. Prices are whole dollars here, as the agent says them;
    `price_cents` is the same price in cents, the way the code keeps money.

    Fields that don't apply are left out of the answer (see `exclude_none` in app.py).
    """

    ok: bool
    message_for_agent: str
    price: int | None = None
    price_text: str | None = None
    price_cents: int | None = None
    new_price: int | None = None
    trip_distance: str | None = None
    weight_class: int | None = None
    pickup_address: str | None = None
    dropoff_address: str | None = None
    stops: list[str] | None = None
    fuel_gallons: int | None = None
    insurance: Insurance | None = None
    need: str | None = None
    vehicle_question: bool | None = None
    decline: bool | None = None
    transfer: bool | None = None
    out_of_service_area: bool | None = None
    what_if: bool | None = None
    lookup_down: bool | None = None
    slow: bool | None = None
    limit_reached: Literal["call", "day"] | None = None
    """The Google budget is spent, for this call or for the whole demo today (budget.py)."""


class ApplyDiscountRequest(BaseModel):
    """What the agent sends to apply_discount. Nothing is required, like in the tool settings."""

    conversation_id: CallId = ""
    caller_phone: Text = ""
    job: MaybeJob = None
    favor_answer: Answer = ""


class ApplyDiscountAnswer(BaseModel):
    ok: bool
    message_for_agent: str
    first_price: int | None = None
    new_price: int | None = None
    discount_amount: int | None = None
    discount: bool | None = None
    need: str | None = None


def _one_of(*allowed: str) -> AfterValidator:
    """A choice from a fixed list, in any upper or lower case ("tow" is "Tow").
    Anything else counts as not said (""), so an odd value never stops a save."""
    spelled = {_plain(choice): choice for choice in allowed}

    def pick(value: str) -> str:
        return spelled.get(_plain(value), "")

    return AfterValidator(pick)


EXTENSION = re.compile(r"(?i)(?<=\d)[\s,;]*(?:extension|ext\.?|x|#)[\s.:]*\d+[\s.]*$")
"""An extension after a number, like " ext 22", "x22" or ", extension 22"."""


def _digits(value: object) -> str:
    """A phone number, digits only (at most 20), however the agent wrote it. A number
    sent as 3105550147.0 loses its ".0" first, and an extension at the end ("ext 22") is
    cut off, so the number keeps its own last digits."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\D", "", EXTENSION.sub("", _text(value)))[:20]


Digits = Annotated[str, BeforeValidator(_digits)]
ReasonSaid = Annotated[str, BeforeValidator(_text), _one_of(*Reason.__args__)]


class SaveDetailsRequest(BaseModel):
    """What the agent sends to save_call_details. Same fields as the agent's tool settings.

    Nothing is required, like in the tool settings: a save must never fail because the
    agent left something out or wrote it oddly. Choices outside their list count as not
    said, numbers and yes/no answers it doesn't have count as not known, and free text
    is cut to 300 characters.
    """

    conversation_id: CallId = ""
    caller_phone: Text = ""
    caller_intent: Annotated[
        Text, _one_of("book", "quote", "cancel", "status", "change", "other")
    ] = ""
    job: MaybeJob = None
    reason: ReasonSaid = ""
    contact_name: Text = ""
    contact_phone: Digits = ""
    contact2_name: Text = ""
    contact2_phone: Digits = ""
    for_someone_else: MaybeBool = None
    driver_calls: Annotated[Text, _one_of("caller", "other", "both")] = ""
    scheduled_at: Text = ""
    pickup_address: Text = ""
    pickup_lat: MaybeNumber = None
    pickup_lng: MaybeNumber = None
    dropoff_address: Text = ""
    dropoff_lat: MaybeNumber = None
    dropoff_lng: MaybeNumber = None
    stops: Annotated[
        list[Stop] | None, BeforeValidator(_stop_list), AfterValidator(_first_stops)
    ] = None
    vehicle_spot: Annotated[
        Text,
        _one_of(
            "Street",
            "Highway shoulder",
            "Underground or parking garage",
            "Alley",
            "Parking lot",
            "In front of a house",
            "Driveway",
            "Other",
        ),
    ] = ""
    vehicle_spot_other: Text = ""
    vehicle_year: Text = ""
    vehicle_make: Text = ""
    vehicle_model: Text = ""
    vehicle_color: Text = ""
    vehicle_type: Annotated[
        Text, _one_of("car_truck", "motorcycle", "offroad", "rv", "trailer", "container")
    ] = ""
    length_ft: MaybeNumber = None
    problem: Text = ""
    vehicle_issue: Annotated[
        Text,
        _one_of(
            "damaged_tire_or_suspension",
            "electrical_issues",
            "not_starting",
            "car_accident",
            "overheating",
            "no_key_for_vehicle",
            "transmission_issues",
            "mechanical_issues",
            "unknown",
            "other",
        ),
    ] = ""
    neutral: Annotated[Said, _one_of("yes", "no", "unknown")] = ""
    drivable: Annotated[Said, _one_of("yes", "no", "unknown")] = ""
    needs_winching: MaybeBool = None
    insurance_full_coverage: Annotated[Said, _one_of("yes", "no", "unsure")] = ""
    insurance_company: Text = ""
    insurance_claim: Text = ""
    fuel_choice: Annotated[Text, _one_of("deliver", "tow_to_station")] = ""
    has_usable_spare: MaybeBool = None
    private_property: Annotated[Said, _one_of("yes", "no")] = ""
    unattended: Annotated[Said, _one_of("yes", "no")] = ""
    key_location: Text = ""
    special_notes: Text = ""
    change_asked: MaybeBool = None
    cancel_reason: Text = ""
    earlier_job_number: Text = ""


class SaveDetailsAnswer(BaseModel):
    """What save_call_details answers. `message_for_agent` tells the agent what to say next."""

    ok: bool
    message_for_agent: str
    saved: bool
    status: str | None = None
    """booked, quote or callback (see jobs.py). Left out when nothing was saved."""
    need: str | None = None


class HoldRequest(BaseModel):
    """What the agent sends to caller_asked_to_wait: only the values ElevenLabs fills in."""

    conversation_id: CallId = ""
    caller_phone: Text = ""


class HoldAnswer(BaseModel):
    ok: bool
    message_for_agent: str


class SessionRequest(BaseModel):
    """What the demo page sends to /api/session."""

    turnstile_token: Annotated[str, StringConstraints(max_length=2048)] = ""
    """The robot check's one-time token. Only needed when the visitor has no working ticket."""


class SessionAnswer(BaseModel):
    """How many calls are left today, for the demo page to show."""

    your_calls_left: int
    demo_calls_left: int


class CodeRequest(BaseModel):
    """What the demo page sends to /api/code when the visitor wants to call the number."""

    turnstile_token: Annotated[str, StringConstraints(max_length=2048)] = ""
    """A fresh robot check token, made for starting a call (its action is "call"): a code
    starts a call, so it needs the same check as a browser call."""


class CodeAnswer(BaseModel):
    """The visitor's phone code, for calling the demo number instead of using the browser."""

    code: str
    """4 digits, typed on the phone's keypad. It works once."""
    seconds_left: int
    """How long the code still works (a new one works for 10 minutes)."""
    phone_number: str
    """The number to call, written the way people read it: (424) 367-1421."""


class TokenRequest(BaseModel):
    """What the demo page sends to /api/token when the visitor presses "Talk to the dispatcher"."""

    turnstile_token: Annotated[str, StringConstraints(max_length=2048)] = ""
    """A fresh robot check token, made for starting a call (its action is "call")."""


class TokenAnswer(BaseModel):
    """Everything the page needs to start the call with ElevenLabs' browser client."""

    conversation_token: str
    """ElevenLabs' pass for this one call (for its WebRTC connection), good for 15 minutes."""
    conversation_id: str
    """ElevenLabs' id for this call, so the page can find it on the board."""
    dynamic_variables: dict[str, str]
    """The values the call starts with. The page passes them on unchanged."""
    start_procedure_ids: list[str]
    """The agent's procedures that start with the call."""
    your_calls_left: int
    demo_calls_left: int


class PriceLine(BaseModel):
    """One line of a price, like "14 more miles at $5 a mile" and 7000 cents."""

    label: str
    cents: int


class PriceBreakdown(BaseModel):
    """How get_quote worked out a price, saved with it (the job card shows it later)."""

    meters: int = 0
    """The tow's driving distance from Google Routes. 0 for roadside help."""
    billed_miles: int = 0
    """The miles the price counts: every started mile."""
    lines: list[PriceLine]
    """The price, line by line. They add up to the price."""
    arrives_at: str | None = None
    """When the driver comes, for a job wanted later (Los Angeles time, like
    "2026-12-25T09:00:00-08:00"), or None for "as soon as possible"."""
    route: list[tuple[float, float]] = []
    """The line of a tow's route, as latitude and longitude pairs, for the job card's map.
    Empty for roadside help and for prices saved before the map was added."""


class Fact(BaseModel):
    """One thing on a job card, like "Goes into neutral" and "Yes"."""

    label: str
    text: str


class TextMessage(BaseModel):
    """The text a booked customer would get. The demo shows it on the page and sends nothing."""

    to_last4: str | None = None
    """The last 4 digits of the number it would go to."""
    text: str
    """The message, one line per line."""


class MapPicture(BaseModel):
    """Where the page finds the map of a job."""

    url: str
    """On our own server (/voice/api/map), never at Google."""
    has_route: bool
    """True for a tow (the route, a car and a flag), False for roadside help (only the car)."""


class JobCard(BaseModel):
    """One job on the live board. Money is in whole cents."""

    job: int
    status: str
    """booked, quote (a price the caller kept) or callback (a person calls them back)."""
    service: str
    """Tow, Accident, Jump Start and so on."""
    pickup: str
    dropoff: str | None = None
    vehicle: str | None = None
    price_cents: int | None = None
    """The price get_quote gave, before the discount. None when there's no price."""
    discount_cents: int | None = None
    you_pay_cents: int | None = None
    """What the caller pays: the price minus the discount, or 0 when insurance pays."""
    insurance_pays: bool = False
    trip_miles: float | None = None
    """A tow's driving distance in miles, to one decimal. None for roadside help."""
    billed_miles: int | None = None
    """The miles the price counts (every started mile), only when they're more than the
    miles the hook-up includes, so they change the price."""
    price_lines: list[PriceLine] | None = None
    """How the price was worked out, line by line, before the discount."""
    customer: str | None = None
    """The caller's name, as they gave it."""
    phone_last4: str | None = None
    """The last 4 digits of the caller's number. The whole number is never saved."""
    noted: list[Fact] = []
    """What the dispatcher wrote down: what's wrong, neutral, keys, notes and so on."""
    text_message: TextMessage | None = None
    """For a booked job, the text the customer would get."""
    stops: list[str] = []
    """A tow's stops on the way, in order (the trip's miles include them)."""
    map: MapPicture | None = None
    """The map of what was priced, or None when there's nothing sure to draw."""
    handoff: str | None = None
    """For a job a person finishes (callback), why, in plain words."""
    no_price: str | None = None
    """For a job with no price that no person finishes (callback), why, in plain words:
    a vehicle BSV Towing doesn't work on, or no price given."""
    change_asked: bool = False
    """The caller asked to change a booked job, so the office would call back about it."""


class ScoreReason(BaseModel):
    """One line of a call's score, like "Booked the job" and 10 points."""

    points: int
    """What it adds or takes off. 0 for something worth knowing that changes nothing."""
    text: str
    """Our own words."""
    quote: str | None = None
    """What someone said in the call that shows it. Only for the visitor's own page."""


SCORE_REASONS = TypeAdapter(list[ScoreReason])
"""Turns a score's reasons into the text the database keeps, and back."""


class CallReview(BaseModel):
    """What the review after a call found (see after_call.py), for the visitor's own page."""

    score: int | None
    """1 to 10, or None for a call that gets no score."""
    no_score: str | None = None
    """Why there's no score, in plain words. None when there is one."""
    reasons: list[ScoreReason]
    """What the score is made of, like the lines of a receipt."""
    seconds: int
    """How long the call lasted."""
    cost_cents: int | None
    """About what the call cost to run, or None when ElevenLabs didn't say."""


class CallCard(BaseModel):
    """One of the visitor's calls on the live board, with the jobs saved in it."""

    conversation_id: str
    started_at: str
    """When the call was started, in UTC, like "2026-12-07T23:31:00Z"."""
    way: Literal["browser", "phone"]
    """How the call came in."""
    code: str | None = None
    """For a phone call, the 4-digit code typed to start it (used up, since a code works
    once). A new phone call with the code the page shows tells the page its code was used."""
    jobs: list[JobCard]
    review: CallReview | None = None
    """The call's score, or None until it's scored (about half a minute after it ends)."""


class BoardAnswer(BaseModel):
    """The live board: this visitor's calls from the last day, newest first."""

    your_calls_left: int
    demo_calls_left: int
    calls: list[CallCard]

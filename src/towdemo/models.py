"""The shapes of the data coming in and going out (Pydantic).

Pydantic checks every request against these shapes, so the rest of the code
can trust what it gets.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator


class Hello(BaseModel):
    service: str
    python: str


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


class FindPlaceRequest(BaseModel):
    """What the agent sends to find_place. Same fields as the agent's tool settings.

    Only `role` and `query` are required, like in the tool settings. A new required
    field here would make every lookup fail until the tool settings change too.
    """

    role: Literal["pickup", "stop", "dropoff"]
    query: str
    conversation_id: str = ""
    caller_phone: str = ""
    cross_streets: bool = False
    dropoff_query: str = ""
    near_lat: float | None = None
    near_lng: float | None = None
    nearest: bool = False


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


def _number_or_none(value: object) -> object:
    """The agent sometimes sends "", "unknown" or 0 for a number it doesn't have yet.

    Those become None (not known), so the tool asks for it instead of failing.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return value if value != 0 else None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
        return number if number != 0 else None
    return None


def _bool_or_none(value: object) -> object:
    if isinstance(value, bool) or value is None:
        return value
    said = str(value).strip().lower()
    if said in ("true", "yes", "1"):
        return True
    if said in ("false", "no", "0"):
        return False
    return None


MaybeNumber = Annotated[float | None, BeforeValidator(_number_or_none)]
MaybeWhole = Annotated[int | None, BeforeValidator(_number_or_none)]
MaybeBool = Annotated[bool | None, BeforeValidator(_bool_or_none)]

Reason = Literal[
    "Tow", "Accident", "Winch Out", "Tire Service", "Fuel Delivery", "Lock-Out", "Jump Start"
]


class Stop(BaseModel):
    address: str = ""
    lat: MaybeNumber = None
    lng: MaybeNumber = None


class GetQuoteRequest(BaseModel):
    """What the agent sends to get_quote. Same fields as the agent's tool settings.

    Only `reason` and the pickup are required, like in the tool settings. Everything
    else may be missing: then get_quote says what to ask next. Numbers and yes/no
    answers the agent doesn't have yet ("unknown", "", 0) count as not known.
    """

    reason: Reason
    pickup_address: str
    pickup_lat: MaybeNumber
    pickup_lng: MaybeNumber
    conversation_id: str = ""
    caller_phone: str = ""
    dropoff_address: str = ""
    dropoff_lat: MaybeNumber = None
    dropoff_lng: MaybeNumber = None
    stops: list[Stop] | None = None
    vehicle_year: str = ""
    vehicle_make: str = ""
    vehicle_model: str = ""
    vehicle_color: str = ""
    vehicle_said: str = ""
    make_confirmed: MaybeBool = None
    vehicle_type: str = ""
    length_ft: MaybeNumber = None
    weight_class: MaybeWhole = None
    is_loaded: MaybeBool = None
    drivable: str = ""
    vehicle_issue: str = ""
    issue_said: str = ""
    goes_into_neutral: str = ""
    accident: MaybeBool = None
    full_coverage: MaybeBool = None
    crash_long_ago: MaybeBool = None
    own_dropoff_anyway: MaybeBool = None
    needs_winching: MaybeBool = None
    has_usable_spare: MaybeBool = None
    storage_days: MaybeWhole = None
    dropoff_is_our_yard: MaybeBool = None
    scheduled_at: str = ""
    what_if: MaybeBool = None
    job: MaybeWhole = None
    change_of: str = ""
    said_so_far: str = ""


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


class ApplyDiscountRequest(BaseModel):
    """What the agent sends to apply_discount. Nothing is required, like in the tool settings."""

    conversation_id: str = ""
    caller_phone: str = ""
    job: MaybeWhole = None
    favor_answer: str = ""


class ApplyDiscountAnswer(BaseModel):
    ok: bool
    message_for_agent: str
    first_price: int | None = None
    new_price: int | None = None
    discount_amount: int | None = None
    discount: bool | None = None
    need: str | None = None

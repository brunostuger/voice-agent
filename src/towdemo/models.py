"""The shapes of the data coming in and going out (Pydantic).

Pydantic checks every request against these shapes, so the rest of the code
can trust what it gets.
"""

from typing import Literal

from pydantic import BaseModel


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

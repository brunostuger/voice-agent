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

"""The live board: the job cards a visitor sees on the demo page during and after a call.

The page asks for the board every 2 seconds. It only ever holds this visitor's own calls
from the last day (their ticket picks them), newest first, with the jobs the agent saved
in each one. A card holds a few plain facts, never everything the agent saved:

- What was priced comes from get_quote's own copy of the trip: the service, the places
  and the vehicle get_quote was asked to price (each place's map point had to come from
  find_place) and the price it worked out. Only the color comes from what the agent saved,
  when it saved a real one, because it doesn't change the price and a caller may correct
  it after the price. The agent's saves are merged, so a blank never erases a color.
  A job with no price (a person calls back) shows what the agent saved instead.
- What the caller pays: the price minus the discount, or nothing when their insurance pays.

Money is in whole cents, like everywhere else. Everything on a card came from a caller or
from Google, so the page must show it as plain text, never as HTML.
"""

import json
import logging
from typing import Any

from pydantic import ValidationError

from towdemo.database import BoardRow
from towdemo.jobs import is_placeholder
from towdemo.models import CallCard, GetQuoteRequest, JobCard
from towdemo.quotes import dropoff_name, insurance_pays, is_tow, service_of

logger = logging.getLogger(__name__)

BOARD_HOURS = 24
"""How far back the board goes."""
MOST_CALLS = 10
"""The most calls the board shows (a visitor can start at most a few a day)."""


def board(rows: list[BoardRow]) -> list[CallCard]:
    """The visitor's calls, newest first, each with its job cards. The rows come newest call
    first, then by job number; a call with no job yet has one row with no job."""
    calls: list[CallCard] = []
    for row in rows:
        if not calls or calls[-1].conversation_id != row.conversation_id:
            calls.append(
                CallCard(
                    conversation_id=row.conversation_id,
                    started_at=_utc(row.started_at),
                    way="phone" if row.way == "phone" else "browser",
                    code=row.code if row.way == "phone" else None,
                    jobs=[],
                )
            )
        if row.job is not None:
            calls[-1].jobs.append(job_card(row))
    return calls


def job_card(row: BoardRow) -> JobCard:
    """One job's card, from get_quote's copy of the trip when there is one."""
    trip = _priced_trip(row.priced_trip)
    saved = _details(row.details)
    discount = row.discount_cents or 0
    price = row.price_cents
    card = JobCard(
        job=row.job or 1,
        status=row.status or "",
        service=_text(saved.get("reason")),
        pickup=_text(saved.get("pickup_address")),
        dropoff=_text(saved.get("dropoff_address")) or None,
        vehicle=_vehicle(saved) or None,
        price_cents=price,
        discount_cents=discount if price is not None and discount else None,
        you_pay_cents=None if price is None else max(0, price - discount),
    )
    if trip is None:
        return card
    pays = insurance_pays(trip)
    update: dict[str, Any] = {
        "service": service_of(trip),
        "pickup": _text(trip.pickup_address),
        "dropoff": (_text(dropoff_name(trip)) or None) if is_tow(trip) else None,
        "vehicle": _vehicle(trip.model_dump(), _text(saved.get("vehicle_color"))) or None,
        "insurance_pays": pays,
    }
    if pays and price is not None:
        # The insurance pays the whole bill, so the caller pays nothing and no discount shows.
        update |= {"you_pay_cents": 0, "discount_cents": None}
    return card.model_copy(update=update)


def _priced_trip(saved: str | None) -> GetQuoteRequest | None:
    if not saved:
        return None
    try:
        return GetQuoteRequest.model_validate_json(saved)
    except ValidationError:
        logger.warning("A job's priced trip didn't read back")
        return None


def _details(saved: str | None) -> dict[str, Any]:
    try:
        found = json.loads(saved or "{}")
    except ValueError:
        logger.warning("A job's details didn't read back")
        return {}
    return found if isinstance(found, dict) else {}


def _text(value: Any) -> str:
    return "" if not isinstance(value, str) or is_placeholder(value) else value.strip()


def _vehicle(fields: dict[str, Any], color: str = "") -> str:
    """The vehicle in a few words, like "2015 Honda Civic, gray" or "Harley Sportster, red".
    `color`, when given, wins over the color in `fields`. Nothing when it has no name (a
    color alone isn't a vehicle)."""
    color = color or _text(fields.get("vehicle_color"))
    make_model = " ".join(
        part
        for part in (_text(fields.get("vehicle_make")), _text(fields.get("vehicle_model")))
        if part
    )
    if _text(fields.get("vehicle_type")).lower() == "motorcycle":
        # The make and model first, like get_quote: in a crash call, what the caller said
        # often describes the other car.
        what = make_model or _text(fields.get("vehicle_said")) or "motorcycle"
    else:
        what = " ".join(part for part in (_text(fields.get("vehicle_year")), make_model) if part)
    return f"{what}, {color}" if what and color else what


def _utc(saved: str) -> str:
    """The database's "2026-12-07 23:31:00" (always UTC) as "2026-12-07T23:31:00Z"."""
    return saved.replace(" ", "T") + "Z"

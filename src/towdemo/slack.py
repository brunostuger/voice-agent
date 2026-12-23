"""The Slack message after each demo call: how it went, in a few short lines.

It goes to one channel through Slack's incoming webhook. Other people can read that
channel, so the message holds no names, no phone numbers and nothing anyone said: only
our own words, the cities (from Google's addresses), the price, the score, the length and
the cost, with a link to the call for whoever can sign in to the ElevenLabs account.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol

from towdemo.google import HttpError, JsonObject
from towdemo.models import ScoreReason
from towdemo.pricing import dollars

logger = logging.getLogger(__name__)

WEBHOOK_START = "https://hooks.slack.com/"
POST_SECONDS = 5.0
CALL_LINK = "https://elevenlabs.io/app/agents/history/"

HEADLINES = {
    "booked": "booked",
    "handed_off": "passed to a person",
    "turned_away": "turned away",
    "quoted": "price given, not booked",
    "no_price": "no price given",
    "silent": "the caller never spoke",
    "changed": "the visitor changed its settings, so it gets no score",
}


class SlackHttp(Protocol):
    """What posting needs from the web client."""

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str: ...


@dataclass(frozen=True)
class CallNews:
    """What the message says about a call."""

    conversation_id: str
    way: str
    """browser or phone."""
    outcome: str
    score: int | None
    reasons: list[ScoreReason]
    seconds: int
    cost_cents: int | None
    service: str = ""
    pickup_city: str = ""
    dropoff_city: str = ""
    pays_cents: int | None = None


def message(news: CallNews) -> str:
    """The message, in Slack's own markup (*bold*, <link|words>)."""
    grade = f", {news.score}/10" if news.score is not None else ""
    lines = [f"*Demo call: {HEADLINES.get(news.outcome, 'finished')}{grade}*"]
    places = " → ".join(_safe(city) for city in (news.pickup_city, news.dropoff_city) if city)
    price = "" if news.pays_cents is None else dollars(news.pays_cents)
    job = " · ".join(part for part in (_safe(news.service), places, price) if part)
    if job:
        lines.append(job)
    # Our own words and the points, never the quotes: those are what someone said.
    why = [f"{reason.text} ({reason.points:+d})" for reason in news.reasons if reason.points]
    if why:
        lines.append("Why: " + ", ".join(why))
    cost = "cost unknown" if news.cost_cents is None else f"cost ${news.cost_cents / 100:.2f}"
    kind = "Phone call" if news.way == "phone" else "Browser call"
    lines.append(f"{kind}, {_length(news.seconds)}, {cost}")
    lines.append(f"<{CALL_LINK}{news.conversation_id}|Open the call in ElevenLabs>")
    return "\n".join(lines)


async def post(http: SlackHttp, webhook_url: str, text: str) -> bool:
    """Posts the message once. False when Slack didn't take it: that's logged and not tried
    again, so a slow answer can never post the same call twice."""
    if not webhook_url.startswith(WEBHOOK_START):
        logger.error("SLACK_WEBHOOK_URL is not set, so no message was posted")
        return False
    try:
        async with asyncio.timeout(POST_SECONDS):
            await http.post_text(webhook_url, {"text": text}, headers={})
    except Exception as error:
        # Only the kind of error and its status: the address itself is a secret.
        status = error.status if isinstance(error, HttpError) else "-"
        logger.error("Slack didn't take the message: %s %s", type(error).__name__, status)
        return False
    return True


def _length(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def _safe(text: str) -> str:
    """Slack's three special characters, written so they can't start a link or a mention."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

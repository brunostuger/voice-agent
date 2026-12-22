"""Tests for the Slack message: what it says, and what it never says."""

import asyncio
import logging
from dataclasses import replace

import pytest

from towdemo import slack
from towdemo.google import HttpError, JsonObject
from towdemo.models import ScoreReason
from towdemo.slack import CallNews, message, post

pytestmark = pytest.mark.anyio
WEBHOOK = "https://hooks.slack.com/services/T000/B000/never-logged"

NEWS = CallNews(
    conversation_id="conv_test1",
    way="phone",
    outcome="booked",
    score=9,
    reasons=[
        ScoreReason(points=10, text="Booked the job"),
        ScoreReason(points=0, text="Sounded happy", quote="Thank you, I'm Pat Example"),
        ScoreReason(points=-1, text="Pushed back a little on the price", quote="Too much, man"),
    ],
    seconds=106,
    cost_cents=38,
    service="Tow",
    pickup_city="Los Angeles",
    dropoff_city="Santa Monica",
    pays_cents=160_00,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeSlack:
    def __init__(self, error: Exception | None = None, pause: float = 0.0) -> None:
        self.error = error
        self.pause = pause
        self.posted: list[tuple[str, JsonObject]] = []

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str:
        self.posted.append((url, body))
        await asyncio.sleep(self.pause)
        if self.error:
            raise self.error
        return "ok"


def test_the_whole_message() -> None:
    assert message(NEWS) == (
        "*Demo call: booked, 9/10*\n"
        "Tow · Los Angeles → Santa Monica · $160\n"
        "Why: Booked the job (+10), Pushed back a little on the price (-1)\n"
        "Phone call, 1 min 46 s, cost $0.38\n"
        "<https://elevenlabs.io/app/agents/history/conv_test1|Open the call in ElevenLabs>"
    )


def test_nothing_anyone_said_is_in_it() -> None:
    assert "Pat" not in message(NEWS) and "Too much" not in message(NEWS)


def test_a_call_with_nothing_to_say_about_a_job() -> None:
    quiet = CallNews("conv_test1", "browser", "silent", None, [], 9, None)
    assert message(quiet).splitlines()[:-1] == [
        "*Demo call: the caller never spoke*",
        "Browser call, 9 s, cost unknown",
    ]


def test_a_place_name_cant_make_a_link_or_a_mention() -> None:
    text = message(replace(NEWS, pickup_city="<!channel> & <http://x|y>"))
    assert "&lt;!channel&gt; &amp; &lt;http://x|y&gt;" in text


async def test_it_is_posted_once_and_a_failure_is_only_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = FakeSlack()
    assert await post(good, WEBHOOK, "Hello")
    assert good.posted == [(WEBHOOK, {"text": "Hello"})]

    monkeypatch.setattr(slack, "POST_SECONDS", 0.01)
    caplog.set_level(logging.INFO)
    for http in (FakeSlack(HttpError(403, WEBHOOK)), FakeSlack(pause=5)):
        assert not await post(http, WEBHOOK, "Hello")
        assert len(http.posted) == 1
    assert "403" in caplog.text and "never-logged" not in caplog.text


@pytest.mark.parametrize("address", ["", "https://example.com/hook"])
async def test_only_slacks_own_address_gets_the_message(address: str) -> None:
    http = FakeSlack()
    assert not await post(http, address, "Hello")
    assert http.posted == []

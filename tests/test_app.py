"""Tests for the web routes, with a fake database and fake secrets."""

import asyncio
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from saved_google import saved_google
from sqlite_d1 import SqliteD1
from towdemo import budget, places, quotes
from towdemo.app import app, get_database, get_env, get_google
from towdemo.database import D1Database
from towdemo.signatures import sign_elevenlabs_payload

SECRET = "test-secret"
TOOL_SECRET = "test-tool-secret"

REPORT = json.dumps(
    {
        "type": "post_call_transcription",
        "event_timestamp": 1_764_720_000,
        "data": {
            "agent_id": "agent_demo",
            "conversation_id": "conv_123",
            "transcript": [{"role": "agent", "message": "Bruno's Towing, how can I help?"}],
        },
    }
).encode()


@dataclass
class FakeEnv:
    ELEVENLABS_WEBHOOK_SECRET: str = SECRET
    AGENT_TOOL_SECRET: str = TOOL_SECRET
    GOOGLE_MAPS_API_KEY: str = "test-key"
    DB: object = None


class FakeDatabase:
    def __init__(self, reachable: bool = True) -> None:
        self.reachable = reachable

    async def is_reachable(self) -> bool:
        return self.reachable


@pytest.fixture
def client() -> Iterator[TestClient]:
    # One database for the whole test, so one tool request sees what an earlier one saved.
    database = D1Database(SqliteD1())
    app.dependency_overrides[get_env] = lambda: FakeEnv()
    app.dependency_overrides[get_database] = lambda: database
    app.dependency_overrides[get_google] = lambda: saved_google()[0]
    yield TestClient(app)
    app.dependency_overrides.clear()


def post_report(client: TestClient, body: bytes, signature: str | None) -> Response:
    headers = {"content-type": "application/json"}
    if signature is not None:
        headers["ElevenLabs-Signature"] = signature
    return client.post("/after-call", content=body, headers=headers)


def test_hello_says_which_python_runs_it(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["service"] == "Bruno's Towing demo backend"
    assert response.json()["python"].startswith("3.")


def test_health_is_ok_when_the_database_answers(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["database"] == "ok"


def test_health_fails_when_the_database_does_not_answer(client: TestClient) -> None:
    app.dependency_overrides[get_database] = lambda: FakeDatabase(reachable=False)
    assert client.get("/health").status_code == 503


def test_after_call_accepts_a_signed_report(client: TestClient) -> None:
    signature = sign_elevenlabs_payload(REPORT, SECRET, timestamp=int(time.time()))
    response = post_report(client, REPORT, signature)
    assert response.status_code == 200
    assert response.json() == {"status": "received"}


def test_after_call_rejects_an_unsigned_report(client: TestClient) -> None:
    assert post_report(client, REPORT, signature=None).status_code == 401


def test_after_call_rejects_a_forged_report(client: TestClient) -> None:
    signature = sign_elevenlabs_payload(REPORT, "guessed-secret", timestamp=int(time.time()))
    assert post_report(client, REPORT, signature).status_code == 401


def test_after_call_rejects_a_signed_report_with_the_wrong_shape(client: TestClient) -> None:
    body = b'{"hello": "world"}'
    signature = sign_elevenlabs_payload(body, SECRET, timestamp=int(time.time()))
    assert post_report(client, body, signature).status_code == 400


def test_after_call_fails_loudly_when_the_secret_is_missing(client: TestClient) -> None:
    app.dependency_overrides[get_env] = lambda: FakeEnv(ELEVENLABS_WEBHOOK_SECRET="")
    signature = sign_elevenlabs_payload(REPORT, SECRET, timestamp=int(time.time()))
    assert post_report(client, REPORT, signature).status_code == 500


def find_place(client: TestClient, secret: str | None) -> Response:
    headers = {"X-Tool-Secret": secret} if secret is not None else {}
    body = {"role": "pickup", "query": "Burbank", "conversation_id": "conv_routetest1"}
    return client.post("/agent/find-place", json=body, headers=headers)


def test_find_place_answers_the_agent(client: TestClient) -> None:
    response = find_place(client, TOOL_SECRET)
    assert response.status_code == 200
    assert response.json()["covered"] is True
    # Fields that don't apply are left out, so the agent reads only what matters.
    assert None not in response.json().values()


def test_find_place_turns_away_requests_without_the_secret(client: TestClient) -> None:
    assert find_place(client, secret=None).status_code == 401
    assert find_place(client, secret="guessed").status_code == 401


def test_find_place_stays_locked_until_the_secret_is_set(client: TestClient) -> None:
    app.dependency_overrides[get_env] = lambda: FakeEnv(AGENT_TOOL_SECRET="")
    assert find_place(client, secret="").status_code == 503


def test_find_place_needs_a_role_and_a_query(client: TestClient) -> None:
    response = client.post(
        "/agent/find-place", json={"query": "Burbank"}, headers={"X-Tool-Secret": TOOL_SECRET}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("path", ["/agent/quote", "/agent/discount"])
def test_the_price_tools_turn_away_requests_without_the_secret(
    client: TestClient, path: str
) -> None:
    body = {"reason": "Tow", "pickup_address": "", "pickup_lat": 0, "pickup_lng": 0}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"X-Tool-Secret": "guessed"}).status_code == 401


def test_get_quote_answers_the_agent(client: TestClient) -> None:
    app.dependency_overrides[get_database] = lambda: D1Database(SqliteD1())
    # Nothing known yet, so it answers at once with the first question.
    body = {"reason": "Tow", "pickup_address": "", "pickup_lat": "", "pickup_lng": ""}
    response = client.post("/agent/quote", json=body, headers={"X-Tool-Secret": TOOL_SECRET})
    assert response.status_code == 200
    assert response.json()["need"] == "pickup"
    assert None not in response.json().values()


def test_apply_discount_answers_the_agent(client: TestClient) -> None:
    app.dependency_overrides[get_database] = lambda: D1Database(SqliteD1())
    body = {"conversation_id": "conv_123", "favor_answer": ""}
    response = client.post("/agent/discount", json=body, headers={"X-Tool-Secret": TOOL_SECRET})
    assert response.status_code == 200
    assert response.json()["need"] == "favor"


@pytest.mark.parametrize("path", ["/agent/save-details", "/agent/hold"])
def test_the_save_and_hold_tools_turn_away_requests_without_the_secret(
    client: TestClient, path: str
) -> None:
    body = {"conversation_id": "conv_123"}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"X-Tool-Secret": "guessed"}).status_code == 401
    app.dependency_overrides[get_env] = lambda: FakeEnv(AGENT_TOOL_SECRET="")
    assert client.post(path, json=body, headers={"X-Tool-Secret": ""}).status_code == 503


def test_save_details_answers_the_agent(client: TestClient) -> None:
    app.dependency_overrides[get_database] = lambda: D1Database(SqliteD1())
    # No call id, so nothing is saved and the answer comes back without the booking wait.
    body = {"caller_intent": "book", "contact_name": "Pat", "stops": "none", "job": "x"}
    response = client.post("/agent/save-details", json=body, headers={"X-Tool-Secret": TOOL_SECRET})
    assert response.status_code == 200
    assert response.json()["saved"] is False
    assert response.json()["need"] == "call_id"
    assert None not in response.json().values()


def test_the_hold_answers_the_agent(client: TestClient) -> None:
    response = client.post("/agent/hold", json={}, headers={"X-Tool-Secret": TOOL_SECRET})
    assert response.status_code == 200
    assert "skip_turn" in response.json()["message_for_agent"]


def test_the_health_check_runs_real_sql() -> None:
    assert asyncio.run(D1Database(SqliteD1()).is_reachable())


def test_a_whole_call_goes_from_a_lookup_to_a_price_with_google_counted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No waiting on purpose in this test: the tools' pauses are tested in their own files.
    place_timing, quote_timing = places.Timing, quotes.Timing
    monkeypatch.setattr(places, "Timing", lambda: place_timing(least_seconds=0))
    monkeypatch.setattr(quotes, "Timing", lambda: quote_timing(price_seconds=0, question_seconds=0))
    # One fixed day, so a test running at midnight never counts in two days.
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-07")
    call = "conv_routetest2"
    headers = {"X-Tool-Secret": TOOL_SECRET}
    found = client.post(
        "/agent/find-place",
        json={
            "role": "pickup",
            "query": "Dodger Stadium",
            "dropoff_query": "Santa Monica Pier",
            "conversation_id": call,
        },
        headers=headers,
    ).json()
    pickup, dropoff = found["pickup"], found["dropoff"]
    quote = client.post(
        "/agent/quote",
        json={
            "conversation_id": call,
            "reason": "Jump Start",
            "pickup_address": pickup["address"],
            "pickup_lat": pickup["lat"],
            "pickup_lng": pickup["lng"],
            "vehicle_year": "2015",
            "vehicle_make": "Honda",
            "vehicle_model": "Civic",
            "vehicle_color": "gray",
        },
        headers=headers,
    ).json()
    assert quote["price"] in (65, 90)  # $65, or $90 at night and on weekends
    # The drop-off was never priced, so a made-up point there still gets "look it up".
    made_up = client.post(
        "/agent/quote",
        json={
            "conversation_id": call,
            "reason": "Tow",
            "pickup_address": pickup["address"],
            "pickup_lat": pickup["lat"],
            "pickup_lng": pickup["lng"],
            "dropoff_address": dropoff["address"],
            "dropoff_lat": dropoff["lat"] + 0.01,
            "dropoff_lng": dropoff["lng"],
            "vehicle_year": "2015",
            "vehicle_make": "Honda",
            "vehicle_model": "Civic",
            "vehicle_color": "gray",
            "vehicle_issue": "not_starting",
            "goes_into_neutral": "yes",
        },
        headers=headers,
    ).json()
    assert made_up["need"] == "dropoff"
    # Both places were searched once, and counted for this call: the count is now at 2.
    database = app.dependency_overrides[get_database]()
    assert not asyncio.run(database.spend_google("2026-12-07", call, "text_search", 2))
    assert asyncio.run(database.spend_google("2026-12-07", call, "text_search", 3))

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
from test_visitors import FakeSiteverify
from towdemo import budget, places, quotes, visitors
from towdemo.app import (
    app,
    get_database,
    get_env,
    get_google,
    get_http,
    get_session_limit,
)
from towdemo.database import D1Database
from towdemo.google import HttpError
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
    TURNSTILE_SECRET_KEY: str = "test-robot-secret"
    VISITOR_HASH_SECRET: str = "test-visitor-secret-twenty-plus"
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


# The demo page's visitor route


class FakeRateLimit:
    """Allows `limit` requests per key, like one Cloudflare location would."""

    def __init__(self, limit: int = 10, broken: bool = False) -> None:
        self.limit = limit
        self.broken = broken
        self.counts: dict[str, int] = {}

    async def allow(self, key: str) -> bool:
        if self.broken:
            raise RuntimeError("rate limiter down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key] <= self.limit


VISITOR_ADDRESS = {"cf-connecting-ip": "203.0.113.7"}


@dataclass
class Visits:
    client: TestClient
    siteverify: FakeSiteverify
    limit: FakeRateLimit
    database: D1Database


@pytest.fixture
def visits(monkeypatch: pytest.MonkeyPatch) -> Iterator[Visits]:
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-07")
    found = Visits(
        # https, like the live site: browsers only send a Secure cookie over https.
        TestClient(app, base_url="https://testserver"),
        FakeSiteverify(),
        FakeRateLimit(),
        D1Database(SqliteD1()),
    )
    app.dependency_overrides[get_env] = lambda: FakeEnv()
    app.dependency_overrides[get_database] = lambda: found.database
    app.dependency_overrides[get_http] = lambda: found.siteverify
    app.dependency_overrides[get_session_limit] = lambda: found.limit
    yield found
    app.dependency_overrides.clear()


def open_session(visits: Visits, token: str = "good-token", **headers: str) -> Response:
    return visits.client.post(
        "/api/session", json={"turnstile_token": token}, headers={**VISITOR_ADDRESS, **headers}
    )


def test_a_new_visitor_gets_a_ticket_and_the_calls_left(visits: Visits) -> None:
    response = open_session(visits)
    assert response.status_code == 200
    assert response.json() == {"your_calls_left": 2, "demo_calls_left": 20}
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{visitors.COOKIE}=")
    for setting in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=2592000"):
        assert setting in cookie
    assert "Domain" not in cookie
    assert visits.siteverify.asked[0]["remoteip"] == "203.0.113.7"


def test_a_visitor_with_a_ticket_needs_no_new_robot_check(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    again = open_session(visits, token="")
    assert again.status_code == 200
    assert "set-cookie" not in again.headers
    assert len(visits.siteverify.asked) == 1


def test_the_calls_left_count_this_visitors_calls(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    ticket = visits.client.cookies[visitors.COOKIE]
    visitor = visitors.visitor_id(ticket)
    assert visitor is not None
    address = visitors.scramble_address("203.0.113.7", FakeEnv().VISITOR_HASH_SECRET)
    assert asyncio.run(visitors.start_call(visits.database, visitor, address, "browser"))
    assert open_session(visits).json() == {"your_calls_left": 1, "demo_calls_left": 19}


def test_a_failed_robot_check_gets_no_ticket(visits: Visits) -> None:
    visits.siteverify.answer = {"success": False, "error-codes": ["invalid-input-response"]}
    response = open_session(visits)
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_no_token_and_no_ticket_gets_no_ticket(visits: Visits) -> None:
    response = open_session(visits, token="")
    assert response.status_code == 403
    assert visits.siteverify.asked == []


def test_a_robot_check_that_isnt_answering_says_try_again(visits: Visits) -> None:
    visits.siteverify.error = HttpError(502, "bad gateway")
    response = open_session(visits)
    assert response.status_code == 503
    assert "set-cookie" not in response.headers


def test_a_token_longer_than_turnstiles_is_turned_away(visits: Visits) -> None:
    assert open_session(visits, token="x" * 2049).status_code == 422
    assert visits.siteverify.asked == []


@pytest.mark.parametrize("address", [None, "", "not-an-address"])
def test_a_request_without_a_real_visitor_address_is_turned_away(
    visits: Visits, address: str | None
) -> None:
    headers = {} if address is None else {"cf-connecting-ip": address}
    response = visits.client.post("/api/session", json={"turnstile_token": "t"}, headers=headers)
    assert response.status_code == 400
    assert visits.siteverify.asked == []


def test_too_many_requests_from_one_address_get_429(visits: Visits) -> None:
    visits.limit.limit = 3
    answers = [open_session(visits) for _ in range(3)]
    # The fourth comes with no ticket, so only the rate limit stops it from a robot check.
    visits.client.cookies.clear()
    answers.append(open_session(visits))
    assert [answer.status_code for answer in answers] == [200, 200, 200, 429]
    assert answers[-1].headers["retry-after"] == "60"
    assert len(visits.siteverify.asked) == 1


class BrokenDatabase(D1Database):
    async def visitor_known(self, visitor_id: str, days: int) -> bool:
        raise RuntimeError("D1 is down")


def test_a_failing_database_says_try_again(visits: Visits) -> None:
    app.dependency_overrides[get_database] = lambda: BrokenDatabase(SqliteD1())
    assert open_session(visits).status_code == 200  # a new visitor never asks visitor_known
    response = open_session(visits)  # now with a ticket, so it does
    assert response.status_code == 503
    assert response.json()["detail"] == "Try again in a moment"


def test_a_broken_rate_limit_locks_the_door(visits: Visits) -> None:
    visits.limit.broken = True
    assert open_session(visits).status_code == 503
    assert visits.siteverify.asked == []


@pytest.mark.parametrize(
    "env",
    [
        FakeEnv(VISITOR_HASH_SECRET=""),
        FakeEnv(VISITOR_HASH_SECRET="x" * 19),
        FakeEnv(TURNSTILE_SECRET_KEY=""),
    ],
)
def test_visits_stay_locked_until_the_secrets_are_set(visits: Visits, env: FakeEnv) -> None:
    app.dependency_overrides[get_env] = lambda: env
    assert open_session(visits).status_code == 503
    assert visits.siteverify.asked == []


def test_visits_stay_locked_without_the_rate_limit(visits: Visits) -> None:
    del app.dependency_overrides[get_session_limit]
    assert open_session(visits).status_code == 503

"""Tests for the web routes, with a fake database and fake secrets."""

import asyncio
import json
import re
import secrets
import time
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from made_up_calls import BOOKED_CALL, elevenlabs_call
from made_up_google import NO_MAP, FakeGoogle, fake_google
from sqlite_d1 import SqliteD1
from test_after_call import FakeWeb
from test_calls import FakeElevenLabs
from test_visitors import FakeSiteverify
from towdemo import budget, phone, places, quotes, visitors
from towdemo.app import (
    LONGEST_BODY,
    app,
    get_after_answering,
    get_board_limit,
    get_database,
    get_elevenlabs,
    get_env,
    get_google,
    get_http,
    get_review_http,
    get_session_limit,
)
from towdemo.calls import START_PROCEDURES, call_start_values, values_fingerprint
from towdemo.database import D1Database
from towdemo.front import front
from towdemo.google import GoogleMaps, HttpError, Picture
from towdemo.models import PriceBreakdown, PriceLine
from towdemo.request_size import LONGEST_REQUEST
from towdemo.signatures import sign_elevenlabs_payload

SECRET = "test-secret"
TOOL_SECRET = "test-tool-secret"

REPORT = json.dumps(
    {
        "type": "post_call_transcription",
        "event_timestamp": 1_764_720_000,
        "data": {
            "agent_id": "agent_test",
            "conversation_id": "conv_123",
            "transcript": [{"role": "agent", "message": "BSV Towing, how can I help?"}],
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
    ELEVENLABS_API_KEY: str = "test-elevenlabs-key"
    ELEVENLABS_AGENT_ID: str = "agent_test"
    TWILIO_ACCOUNT_SID: str = "AC" + "1" * 32
    TWILIO_AUTH_TOKEN: str = "test-twilio-auth-token"
    OPENAI_API_KEY: str = "test-openai-key"
    SLACK_WEBHOOK_URL: str = "https://hooks.slack.com/services/test"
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
    app.dependency_overrides[get_google] = lambda: fake_google()[0]
    app.dependency_overrides[get_review_http] = FakeWeb
    app.dependency_overrides[get_after_answering] = lambda: lambda work: work.close()
    yield TestClient(front)
    app.dependency_overrides.clear()


def post_report(client: TestClient, body: bytes, signature: str | None) -> Response:
    headers = {"content-type": "application/json"}
    if signature is not None:
        headers["ElevenLabs-Signature"] = signature
    return client.post("/after-call", content=body, headers=headers)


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


class Report:
    """Sends signed after-call reports, and runs the work the server leaves for afterwards."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.database = D1Database(SqliteD1())
        self.web = FakeWeb()
        self.work: list[Coroutine[Any, Any, None]] = []
        app.dependency_overrides[get_database] = lambda: self.database
        app.dependency_overrides[get_review_http] = lambda: self.web
        app.dependency_overrides[get_after_answering] = lambda: self.work.append

    def send(self, **changes: str) -> Response:
        report = json.loads(REPORT)
        report["type"] = changes.pop("type", report["type"])
        report["data"] |= changes
        body = json.dumps(report).encode()
        return post_report(
            self.client, body, sign_elevenlabs_payload(body, SECRET, int(time.time()))
        )


def test_a_report_is_answered_first_and_reviewed_after(client: TestClient) -> None:
    report = Report(client)
    call = "conv_123456"
    values = call_start_values()
    asyncio.run(
        visitors.start_call(
            report.database,
            "visitor",
            "address",
            "browser",
            conversation_id=call,
            values_key=values_fingerprint(values),
        )
    )
    report.web.calls[call] = elevenlabs_call(*BOOKED_CALL, conversation_id=call, values=values)
    for _ in range(2):  # ElevenLabs may send the same report again
        assert report.send(conversation_id=call).json() == {"status": "received"}
    assert report.web.posted == []  # answered, and nothing has run yet

    async def afterwards() -> None:
        await asyncio.gather(*report.work)

    asyncio.run(afterwards())
    assert len(report.web.posted) == 1


@pytest.mark.parametrize(
    "changes", [{"type": "post_call_audio"}, {"agent_id": "agent_of_someone_else"}]
)
def test_other_reports_are_received_and_left_alone(
    client: TestClient, changes: dict[str, str]
) -> None:
    report = Report(client)
    assert report.send(**changes).status_code == 200
    assert report.work == []


def test_a_huge_report_is_turned_away_before_its_signature_is_checked(client: TestClient) -> None:
    assert post_report(client, b"x" * (LONGEST_REQUEST + 1), signature=None).status_code == 413


def test_a_real_sized_report_fits(client: TestClient) -> None:
    # A 2-minute call's report is about 110,000 bytes, and a call lasts at most 5 minutes.
    body = REPORT[:-1] + b', "padding": "' + b"x" * 300_000 + b'"}'
    signature = sign_elevenlabs_payload(body, SECRET, timestamp=int(time.time()))
    assert post_report(client, body, signature).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        *("/agent/find-place", "/agent/discount", "/agent/save-details", "/agent/hold"),
        *("/api/session", "/api/token", "/api/code"),
    ],
)
def test_a_huge_request_is_turned_away_before_anyone_asks_who_sent_it(
    client: TestClient, path: str
) -> None:
    huge = b'{"query": "' + b"x" * LONGEST_BODY + b'"}'
    response = client.post(path, content=huge, headers={"content-type": "application/json"})
    assert response.status_code == 413


def test_a_price_late_in_a_long_call_still_fits(client: TestClient) -> None:
    """ElevenLabs sends get_quote the whole conversation so far, and that keeps growing."""
    headers = {"x-tool-secret": TOOL_SECRET}
    asked = {"reason": "Tow", "pickup_address": "", "pickup_lat": "", "pickup_lng": ""}
    long_call = asked | {"said_so_far": "x" * 300_000}
    response = client.post("/agent/quote", json=long_call, headers=headers)
    assert response.status_code == 200
    assert response.json() == client.post("/agent/quote", json=asked, headers=headers).json()
    huge = asked | {"said_so_far": "x" * LONGEST_REQUEST}
    assert client.post("/agent/quote", json=huge, headers=headers).status_code == 413


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/docs/oauth2-redirect", "/openapi.json"])
def test_fastapis_own_pages_are_off(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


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
            "query": "Bluebird Stadium",
            "dropoff_query": "Pelican Pier",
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
    elevenlabs: FakeElevenLabs
    board_limit: FakeRateLimit


@pytest.fixture
def visits(monkeypatch: pytest.MonkeyPatch) -> Iterator[Visits]:
    monkeypatch.setattr(budget, "los_angeles_day", lambda now=None: "2026-12-07")
    found = Visits(
        # https, like the live site: browsers only send a Secure cookie over https.
        TestClient(front, base_url="https://testserver"),
        FakeSiteverify(),
        FakeRateLimit(),
        D1Database(SqliteD1()),
        FakeElevenLabs(),
        FakeRateLimit(limit=120),
    )
    app.dependency_overrides[get_env] = lambda: FakeEnv()
    app.dependency_overrides[get_database] = lambda: found.database
    app.dependency_overrides[get_http] = lambda: found.siteverify
    app.dependency_overrides[get_elevenlabs] = lambda: found.elevenlabs
    app.dependency_overrides[get_session_limit] = lambda: found.limit
    app.dependency_overrides[get_board_limit] = lambda: found.board_limit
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
    # Browsers then refuse this cookie from any other site or subdomain.
    assert cookie.startswith("__Host-")
    for setting in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=2332800"):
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


# Starting a browser call


def start_call(visits: Visits, token: str = "call-token", **headers: str) -> Response:
    return visits.client.post(
        "/api/token", json={"turnstile_token": token}, headers={**VISITOR_ADDRESS, **headers}
    )


def counted_calls(visits: Visits) -> list[str]:
    connection = visits.database._binding.connection  # the test's SQLite
    rows = connection.execute("SELECT conversation_id FROM demo_calls ORDER BY id").fetchall()
    return [found["conversation_id"] for found in rows]


def test_a_visitor_gets_a_pass_for_one_call(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    response = start_call(visits)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    answer = response.json()
    call = "conv_test000000000000000000000001"
    assert answer["conversation_token"] == f"token-for-{call}"
    assert answer["conversation_id"] == call
    assert set(answer["dynamic_variables"]) == set(call_start_values())
    assert answer["dynamic_variables"]["agent_name"] == "Daniel"
    assert answer["start_procedure_ids"] == START_PROCEDURES
    assert (answer["your_calls_left"], answer["demo_calls_left"]) == (1, 19)
    assert counted_calls(visits) == [call]
    # The review after the call compares this with what the call really started with.
    started = asyncio.run(visits.database.started_call(call))
    assert started is not None
    assert started.values_key == values_fingerprint(answer["dynamic_variables"])
    assert visits.elevenlabs.asked == [
        (
            "https://api.elevenlabs.io/v1/convai/conversation/token",
            {"agent_id": "agent_test"},
            {"xi-api-key": "test-elevenlabs-key"},
        )
    ]
    # The second robot check was a fresh one, made for starting a call.
    assert [asked["response"] for asked in visits.siteverify.asked] == ["good-token", "call-token"]


def test_a_visitor_without_a_ticket_gets_no_pass(visits: Visits) -> None:
    response = start_call(visits)
    assert response.status_code == 401
    assert visits.siteverify.asked == []
    assert visits.elevenlabs.asked == []


def test_a_ticket_alone_isnt_enough_the_robot_check_must_pass_again(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    for token in ("", "good-token"):  # none, or a token made for opening a visit
        assert start_call(visits, token=token).status_code == 403
    assert visits.elevenlabs.asked == []
    assert counted_calls(visits) == []


def test_after_two_calls_a_visitor_gets_no_more_passes(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    assert [start_call(visits).status_code for _ in range(3)] == [200, 200, 409]
    assert start_call(visits).json()["detail"] == "No calls left today"
    assert len(visits.elevenlabs.asked) == 2
    assert open_session(visits).json() == {"your_calls_left": 0, "demo_calls_left": 18}


def test_when_elevenlabs_cant_give_a_pass_no_call_is_counted(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    visits.elevenlabs.error = HttpError(503, "busy")
    response = start_call(visits)
    assert response.status_code == 503
    assert counted_calls(visits) == []
    assert open_session(visits).json() == {"your_calls_left": 2, "demo_calls_left": 20}


def test_a_call_id_already_counted_for_someone_else_gets_no_pass(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    visits.elevenlabs.answer = {"token": "t", "conversation_id": "conv_same0000000000000000000001"}
    assert start_call(visits).status_code == 200
    visits.client.cookies.clear()
    assert open_session(visits).status_code == 200  # a second visitor, same address
    response = start_call(visits)
    assert response.status_code == 409
    assert counted_calls(visits) == ["conv_same0000000000000000000001"]


class WritingTheCallFails(D1Database):
    async def start_call(self, *args: Any) -> bool:
        raise RuntimeError("D1 is down")


def test_when_the_call_cant_be_written_down_no_pass_goes_out(visits: Visits) -> None:
    database = WritingTheCallFails(SqliteD1())
    app.dependency_overrides[get_database] = lambda: database
    assert open_session(visits).status_code == 200
    response = start_call(visits)
    assert response.status_code == 503
    assert "conversation_token" not in response.text


class CountFailsAfterTheCall(D1Database):
    async def visitor_calls(self, visitor_id: str, hours: int, most: int) -> list[Any]:
        raise RuntimeError("D1 is down")

    async def count_calls(self, *args: Any) -> Any:
        if self.started:
            raise RuntimeError("D1 is down")
        return await super().count_calls(*args)

    async def start_call(self, *args: Any) -> bool:
        self.started = await super().start_call(*args)
        return self.started

    started = False


def test_a_counted_call_still_gets_its_pass_when_the_count_fails(visits: Visits) -> None:
    database = CountFailsAfterTheCall(SqliteD1())
    app.dependency_overrides[get_database] = lambda: database
    assert open_session(visits).status_code == 200
    response = start_call(visits)
    assert response.status_code == 200
    assert (response.json()["your_calls_left"], response.json()["demo_calls_left"]) == (1, 19)


def test_calls_from_one_address_share_the_rate_limit(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    first = visits.client.cookies[visitors.COOKIE]
    visits.client.cookies.clear()
    assert open_session(visits).status_code == 200  # a second visitor, same address
    visits.limit.limit = 1
    assert start_call(visits).status_code == 200
    # The first visitor still has both calls, but their address has made too many requests.
    visits.client.cookies.clear()
    visits.client.cookies.set(visitors.COOKIE, first)
    assert start_call(visits).status_code == 429
    assert len(visits.elevenlabs.asked) == 1


@pytest.mark.parametrize(
    "env",
    [
        FakeEnv(ELEVENLABS_API_KEY=""),
        FakeEnv(ELEVENLABS_AGENT_ID=""),
        FakeEnv(TURNSTILE_SECRET_KEY=""),
        FakeEnv(VISITOR_HASH_SECRET=""),
    ],
)
def test_calls_stay_locked_until_the_secrets_are_set(visits: Visits, env: FakeEnv) -> None:
    assert open_session(visits).status_code == 200
    app.dependency_overrides[get_env] = lambda: env
    assert start_call(visits).status_code == 503
    assert visits.elevenlabs.asked == []


# The live board


def board(visits: Visits, **headers: str) -> Response:
    return visits.client.get("/api/board", headers={**VISITOR_ADDRESS, **headers})


def test_the_board_needs_a_ticket(visits: Visits) -> None:
    assert board(visits).status_code == 401


def test_the_board_shows_the_visitors_own_call_and_its_job(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    empty = board(visits)
    assert empty.status_code == 200
    assert empty.headers["cache-control"] == "no-store"
    assert empty.json() == {"your_calls_left": 2, "demo_calls_left": 20, "calls": []}

    call = start_call(visits).json()["conversation_id"]
    connection = visits.database._binding.connection
    connection.execute(
        "INSERT INTO jobs (conversation_id, job, status, details, price_cents, discount_cents)"
        " VALUES (?, 1, 'booked', ?, 16000, 1600)",
        (call, json.dumps({"reason": "Tow", "pickup_address": "Bluebird Stadium"})),
    )
    answer = board(visits).json()
    assert (answer["your_calls_left"], answer["demo_calls_left"]) == (1, 19)
    assert [found["conversation_id"] for found in answer["calls"]] == [call]
    assert (answer["calls"][0]["way"], answer["calls"][0]["code"]) == ("browser", None)
    (job,) = answer["calls"][0]["jobs"]
    assert (job["service"], job["pickup"], job["you_pay_cents"]) == (
        "Tow",
        "Bluebird Stadium",
        14400,
    )

    # Another visitor never sees it, even from the same internet address.
    visits.client.cookies.clear()
    assert open_session(visits).status_code == 200
    assert board(visits).json()["calls"] == []


def test_the_board_has_its_own_looser_rate_limit(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    visits.limit.limit = 0  # the visit and call limit is used up
    visits.board_limit.limit = 3
    assert [board(visits).status_code for _ in range(4)] == [200, 200, 200, 429]


# The map


@pytest.fixture
def google(visits: Visits) -> FakeGoogle:
    fake = FakeGoogle()
    app.dependency_overrides[get_google] = lambda: GoogleMaps(fake, "test-key")
    return fake


def booked_tow(visits: Visits) -> str:
    """A visitor with one booked tow. Returns the address of its map, from the board."""
    assert open_session(visits).status_code == 200
    call = start_call(visits).json()["conversation_id"]
    trip = {
        "reason": "Tow",
        "pickup_address": "Bluebird Stadium",
        "pickup_lat": 34.0612,
        "pickup_lng": -118.22,
        "dropoff_address": "Pelican Pier",
        "dropoff_lat": 34.0234,
        "dropoff_lng": -118.5012,
    }
    plan = PriceBreakdown(
        meters=28_500,
        billed_miles=18,
        lines=[PriceLine(label="Tow", cents=160_00)],
        route=[(34.06, -118.22), (34.02, -118.5)],
    )
    visits.database._binding.connection.execute(
        "INSERT INTO jobs (conversation_id, job, status, details, price_cents, priced_trip,"
        " breakdown) VALUES (?, 1, 'booked', '{}', 16000, ?, ?)",
        (call, json.dumps(trip), plan.model_dump_json()),
    )
    return str(board(visits).json()["calls"][0]["jobs"][0]["map"]["url"])


def ask_map(visits: Visits, url: str) -> Response:
    return visits.client.get(url, headers=VISITOR_ADDRESS)


def test_a_visitor_sees_the_map_of_their_own_job(visits: Visits, google: FakeGoogle) -> None:
    response = ask_map(visits, booked_tow(visits))
    assert response.status_code == 200
    assert response.content == NO_MAP.content
    assert response.headers["content-type"] == "image/png"
    # Kept by this visitor's browser only, never by a cache other people share.
    assert response.headers["cache-control"] == "private, max-age=86400"
    assert len(google.maps) == 1
    used = visits.database._binding.connection.execute(
        "SELECT used FROM google_use WHERE api = 'static_map' ORDER BY scope"
    ).fetchall()
    assert [line["used"] for line in used] == [1, 1]  # the day's count and the call's


def test_nobody_else_sees_the_map(visits: Visits, google: FakeGoogle) -> None:
    url = booked_tow(visits)
    visits.client.cookies.clear()
    assert ask_map(visits, url).status_code == 401
    assert open_session(visits).status_code == 200  # another visitor, same internet address
    assert ask_map(visits, url).status_code == 404
    assert google.maps == []


def test_a_job_that_isnt_there_has_no_map(visits: Visits, google: FakeGoogle) -> None:
    url = booked_tow(visits)
    missing = ask_map(visits, url.replace("job=1", "job=2"))
    assert (missing.status_code, missing.headers["cache-control"]) == (404, "no-store")
    assert ask_map(visits, url.replace("job=1", "job=0")).status_code == 422
    assert ask_map(visits, "/api/map").status_code == 422
    assert google.maps == []


def test_one_call_cant_use_up_the_days_maps(visits: Visits, google: FakeGoogle) -> None:
    url = booked_tow(visits)
    most = budget.PER_CALL["static_map"]
    answers = [ask_map(visits, url).status_code for _ in range(most + 1)]
    assert answers == [200] * most + [503]
    assert len(google.maps) == most


@pytest.mark.parametrize("problem", ["refused", "failing", "error on the map", "dropped"])
def test_a_map_that_fails_says_so_and_isnt_kept(
    visits: Visits, google: FakeGoogle, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def dropped(url: str, params: object) -> Picture:
        raise RuntimeError("Network connection lost")

    url = booked_tow(visits)
    if problem == "error on the map":
        google.picture = Picture(NO_MAP.content, "image/png", warning="Failed to fetch image url")
    elif problem == "dropped":
        monkeypatch.setattr(google, "get_picture", dropped)
    else:
        google.status = 403 if problem == "refused" else 500
    response = ask_map(visits, url)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "The map isn't loading"}


def test_the_map_has_the_boards_rate_limit(visits: Visits, google: FakeGoogle) -> None:
    url = booked_tow(visits)
    visits.board_limit.limit = 2
    assert [ask_map(visits, url).status_code for _ in range(3)] == [200, 200, 429]


def test_a_failing_database_leaves_the_board_saying_try_again(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    app.dependency_overrides[get_database] = lambda: CountFailsAfterTheCall(
        visits.database._binding
    )
    response = board(visits)
    assert response.status_code == 503


def test_the_board_stays_locked_without_its_rate_limit(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    del app.dependency_overrides[get_board_limit]
    assert board(visits).status_code == 503


# The visitor's phone code


def get_code(visits: Visits, token: str = "call-for-code", **headers: str) -> Response:
    return visits.client.post(
        "/api/code", json={"turnstile_token": token}, headers={**VISITOR_ADDRESS, **headers}
    )


def test_the_phone_code_needs_a_ticket(visits: Visits) -> None:
    assert get_code(visits).status_code == 401
    assert visits.siteverify.asked == []


def test_a_ticket_alone_gets_no_phone_code_the_robot_check_must_pass_again(
    visits: Visits,
) -> None:
    assert open_session(visits).status_code == 200
    for token in ("", "good-token"):  # none, or a token made for opening a visit
        response = get_code(visits, token=token)
        assert response.status_code == 403
        assert response.json()["detail"] == "The robot check didn't pass"
    connection = visits.database._binding.connection
    assert connection.execute("SELECT count(*) FROM phone_codes").fetchone()[0] == 0


def test_phone_codes_stay_locked_without_the_robot_check_secret(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    app.dependency_overrides[get_env] = lambda: FakeEnv(TURNSTILE_SECRET_KEY="")
    assert get_code(visits).status_code == 503


def test_a_visitor_gets_a_phone_code_and_the_number_to_call(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    response = get_code(visits)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    answer = response.json()
    assert re.fullmatch(r"[0-9]{4}", answer["code"])
    assert answer["seconds_left"] == visitors.CODE_MINUTES * 60
    assert answer["phone_number"] == "(424) 367-1421"
    assert get_code(visits).json()["code"] == answer["code"]


def test_no_phone_code_without_calls_left(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    assert [start_call(visits).status_code for _ in range(2)] == [200, 200]
    response = get_code(visits)
    assert response.status_code == 409
    assert response.json()["detail"] == "No calls left today"


def test_one_address_holds_only_a_few_phone_codes_at_once(visits: Visits) -> None:
    visits.limit.limit = 100
    answers = []
    for _ in range(visitors.CODES_PER_ADDRESS + 1):
        visits.client.cookies.clear()
        assert open_session(visits).status_code == 200
        answers.append(get_code(visits))
    assert [answer.status_code for answer in answers][-2:] == [200, 429]
    assert answers[-1].headers["retry-after"] == "600"
    # Another address still gets one.
    visits.client.cookies.clear()
    elsewhere = {"cf-connecting-ip": "198.51.100.20"}
    assert open_session(visits, **elsewhere).status_code == 200
    assert get_code(visits, **elsewhere).status_code == 200


def test_no_free_phone_code_says_try_again(visits: Visits, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets, "randbelow", lambda _: 42)
    assert open_session(visits).status_code == 200
    assert get_code(visits).json()["code"] == "0042"
    visits.client.cookies.clear()
    assert open_session(visits).status_code == 200
    response = get_code(visits)
    assert response.status_code == 503
    assert response.json()["detail"] == "Try again in a moment"


def test_phone_codes_share_the_visit_rate_limit(visits: Visits) -> None:
    assert open_session(visits).status_code == 200
    visits.limit.limit = 0
    assert get_code(visits).status_code == 429


# Phone calls, from Twilio

TWILIO = FakeEnv()
CALLER = "+14245550100"


def twilio(
    visits: Visits,
    path: str,
    fields: dict[str, str] | None = None,
    *,
    token: str = TWILIO.TWILIO_AUTH_TOKEN,
    signed_for: str = "",
) -> Response:
    """A request like Twilio's: the call's fields as a form, signed with the auth token
    for the exact web address (or for `signed_for`, to test a signature for another one)."""
    form = {
        "AccountSid": TWILIO.TWILIO_ACCOUNT_SID,
        "CallSid": "CA" + "9" * 32,
        "From": CALLER,
        "To": phone.DEMO_NUMBER,
        "CallStatus": "in-progress",
        **(fields or {}),
    }
    url = phone.PUBLIC_ORIGIN + (signed_for or path)
    signature = phone.twilio_signature(url, list(form.items()), token)
    return visits.client.post(path, data=form, headers={"X-Twilio-Signature": signature})


def test_a_call_from_twilio_is_asked_for_the_code(visits: Visits) -> None:
    response = twilio(visits, "/twilio/voice")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    assert 'action="/twilio/code?try=1"' in response.text
    assert phone.WELCOME in response.text


def test_a_request_without_twilios_signature_is_turned_away(visits: Visits) -> None:
    form = {"AccountSid": TWILIO.TWILIO_ACCOUNT_SID, "From": CALLER, "CallSid": "CA1"}
    assert visits.client.post("/twilio/voice", data=form).status_code == 403
    assert twilio(visits, "/twilio/voice", token="a-guessed-token").status_code == 403


def test_a_signature_for_another_web_address_is_turned_away(visits: Visits) -> None:
    response = twilio(visits, "/twilio/code?try=1", {"Digits": "1234"}, signed_for="/twilio/voice")
    assert response.status_code == 403
    response = twilio(visits, "/twilio/code?try=1", {"Digits": "1234"}, signed_for="/twilio/code")
    assert response.status_code == 403


def test_a_signed_request_for_another_twilio_account_is_turned_away(visits: Visits) -> None:
    response = twilio(visits, "/twilio/voice", {"AccountSid": "AC" + "2" * 32})
    assert response.status_code == 403


@pytest.mark.parametrize("path", ["/twilio/voice", "/twilio/code?try=1"])
def test_a_huge_request_is_turned_away(visits: Visits, path: str) -> None:
    assert twilio(visits, path, {"Extra": "x" * 20_000}).status_code == 413


def test_a_huge_request_that_doesnt_say_its_size_is_turned_away(visits: Visits) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(20):
            yield b"x" * 1000  # sent in pieces, with no content-length header

    response = visits.client.post("/twilio/voice", content=chunks())
    assert response.status_code == 413


def test_a_request_that_says_its_huge_is_turned_away_by_its_size(visits: Visits) -> None:
    response = visits.client.post(
        "/twilio/voice", content=b"From=x", headers={"content-length": "20000000"}
    )
    assert response.status_code == 413


@pytest.mark.parametrize(
    "env",
    [
        FakeEnv(TWILIO_AUTH_TOKEN=""),
        FakeEnv(TWILIO_ACCOUNT_SID=""),
        FakeEnv(VISITOR_HASH_SECRET="x" * 19),
    ],
)
def test_phone_calls_stay_locked_until_the_secrets_are_set(visits: Visits, env: FakeEnv) -> None:
    app.dependency_overrides[get_env] = lambda: env
    assert twilio(visits, "/twilio/voice").status_code == 503


@pytest.mark.parametrize("env", [FakeEnv(ELEVENLABS_API_KEY=""), FakeEnv(ELEVENLABS_AGENT_ID="")])
def test_codes_stay_locked_without_the_elevenlabs_secrets(visits: Visits, env: FakeEnv) -> None:
    app.dependency_overrides[get_env] = lambda: env
    assert twilio(visits, "/twilio/code?try=1", {"Digits": "1234"}).status_code == 503


def test_a_phone_call_with_the_pages_code_shows_up_on_that_visitors_board(
    visits: Visits,
) -> None:
    assert open_session(visits).status_code == 200
    code = get_code(visits).json()["code"]
    response = twilio(visits, "/twilio/code?try=1", {"Digits": code})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    assert "<Connect>" in response.text
    assert f"Code {', '.join(code)}." in response.text
    answer = board(visits).json()
    assert (answer["your_calls_left"], answer["demo_calls_left"]) == (1, 19)
    assert [call["conversation_id"] for call in answer["calls"]] == [
        "conv_phone00000000000000000000001"
    ]
    # The board says it's a phone call and which code started it: that's how the page sees
    # that the code it shows was used.
    assert (answer["calls"][0]["way"], answer["calls"][0]["code"]) == ("phone", code)
    # The page's next code is a new one: the first worked once.
    assert get_code(visits).json()["code"] != code


def test_a_wrong_code_on_the_second_try_is_asked_for_a_third_time(visits: Visits) -> None:
    response = twilio(visits, "/twilio/code?try=2", {"Digits": "0000"})
    assert response.status_code == 200
    assert 'action="/twilio/code?try=3"' in response.text


class TriesFail(D1Database):
    async def count_code_try(self, day: str, caller: str, limit: int) -> bool:
        raise RuntimeError("D1 is down")


class CountingFails(D1Database):
    async def count_calls(self, *args: Any) -> Any:
        raise RuntimeError("D1 is down")


def test_a_failing_database_tells_the_caller_to_try_again(visits: Visits) -> None:
    app.dependency_overrides[get_database] = lambda: TriesFail(visits.database._binding)
    response = twilio(visits, "/twilio/code?try=1", {"Digits": "1234"})
    assert response.status_code == 200
    # The code may already be used up, so the caller is told to get a new one.
    assert phone.CODE_NOT_ANSWERING in response.text
    assert "<Hangup/>" in response.text
    # Before any code, the caller gets a busy signal.
    app.dependency_overrides[get_database] = lambda: CountingFails(visits.database._binding)
    response = twilio(visits, "/twilio/voice")
    assert response.status_code == 200
    assert response.text == phone.BUSY  # free, unlike a spoken line
